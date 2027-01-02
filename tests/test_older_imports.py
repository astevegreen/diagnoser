"""The allergies an older version read otherwise from a health-record file: what the brief prints and what the person settles."""

import copy
import hashlib
import json
import re
import shutil
import sqlite3
from html import unescape

import pytest
from fastapi.testclient import TestClient
from test_brief_allergies import DAY, NKA, NOT_CONFIRMED, ORIGIN, PORT, POST, _act, _printed
from test_review import _full_form

from diagnoser import (
    allergy_log, brief, brief_agent, events, evidence, fhir, issues, older_imports, review_save, review_screen,
    rowdrop, rowkey,
)
from diagnoser.errors import UserError
from diagnoser.fixtures import fhir_bundle
from diagnoser.medications import _stamps
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"
SNOMED = "http://snomed.info/sct"
PENICILLIN = {"code": {"text": "Penicillin"}, "note": [{"text": "synthetic note, childhood"}],
              "reaction": [{"manifestation": [{"text": "Hives"}], "severity": "mild"}, {"manifestation": [{"text": "Anaphylaxis"}], "severity": "severe"}]}
OLD_PENICILLIN = {"substance": "Penicillin", "reaction": "Hives; Anaphylaxis", "severity": "mild", "basis": "clinician"}
RIGHT = "Hives (mild); Anaphylaxis (severe); synthetic note, childhood"
CODED = {"code": {"coding": [{"system": RXNORM, "code": "7980"}]}}
PEANUT = {"code": {"text": "Peanut"}, "reaction": [{"manifestation": [{"text": "Rash"}], "severity": "mild"}]}
OLD_PEANUT = {"substance": "Peanut", "reaction": "Rash", "severity": "mild", "basis": "clinician"}
MARK = " (not confirmed)"
WARNING = "<b>Allergies: not confirmed. Please ask the patient.</b>"


def _bundle(fx, *allergies, conditions=()):
    bundle = copy.deepcopy(fhir_bundle())
    kept = [e for e in bundle["entry"] if e["resource"]["resourceType"] not in ("AllergyIntolerance", "Condition")]
    bundle["entry"] = kept + [{"resource": {"resourceType": "AllergyIntolerance"} | a} for a in allergies] + [{"resource": {"resourceType": "Condition"} | c} for c in conditions]
    (fx.data_root / "inbox" / "health-records.json").write_text(json.dumps(bundle), encoding="utf-8")


def _older(fx, rows, *allergies, version=10, **record):
    """The bundle, imported as a version `version` importer left it."""
    _bundle(fx, *allergies)
    assert fhir.run_import(fx.data_root, "desktop", today="2026-11-30").imported == 1
    (path,) = [p for p in (fx.data_root / "verified" / "pa").glob("[0-9a-f]*.json") if json.loads(p.read_text(encoding="utf-8")).get("source_kind") == "fhir"]
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | {"extractor_version": f"fhir-import-{version}", "allergies": rows} | record), encoding="utf-8")
    return path


def _lose(fx):
    shutil.rmtree(fx.data_root / "imports" / "pa" / "fhir")


def _imp(fx):
    (imp,) = older_imports.load(fx.data_root, "pa")
    return imp


def _settle(fx, choice, n=0):
    items = _imp(fx).settled if choice == "undo" else _imp(fx).waiting
    return _act(fx, "settle", doc_id=items[n].doc_id, seen=items[n].key, choice=choice)


def _rows(html):
    """Each allergy the brief prints: what it is, its reaction and its severity, in the alphabet's order."""
    section = html.split('<section id="allergies">')[1].split("</section>")[0]
    return sorted(tuple(unescape(c) for c in re.findall(r'<td>(.*?)</td>', row)[:3]) for row in re.findall(r"<tr>(<td.*?)</tr>", section))


def _db(fx, sql="SELECT substance, reaction, severity, certainty FROM allergies ORDER BY id"):
    conn = sqlite3.connect(f"file:{fx.ctx.cache_db.as_posix()}?mode=ro", uri=True)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


def _drop(fx, path, row=0):
    rec = json.loads(path.read_text(encoding="utf-8"))
    events.append(fx.data_root, "pa", "desktop", events.new(rowdrop.KIND, doc_id=path.stem, table="allergies", row=row, row_key=rowkey.keys(rec, "allergies")[row], status="dropped"))


def _restore(fx, path, row=0):
    rec = json.loads(path.read_text(encoding="utf-8"))
    (after,) = _stamps(fx.data_root, "pa", 1, (*allergy_log.KINDS, rowdrop.KIND))  # an answer just before has its own second
    events.append(fx.data_root, "pa", "desktop", events.new(rowdrop.KIND, after, doc_id=path.stem, table="allergies", row=row, row_key=rowkey.keys(rec, "allergies")[row], status="restored"))


def _correct(fx, path, **changes):
    review_save.reopen(fx.data_root, "pa", path.stem, "desktop")
    review_save.verify(fx.data_root, "pa", path.stem, _full_form(review_screen.screen(fx.data_root, "pa", path.stem), **changes), "desktop")


def test_a_fresh_import_has_nothing_to_settle(fx):
    _bundle(fx, PENICILLIN, CODED)
    fhir.run_import(fx.data_root, "desktop", today="2026-11-30")
    assert _rows(_printed(fx)) == [("Penicillin", RIGHT, ""), ("unnamed allergy (RxNorm 7980)", "", "")]
    assert older_imports.load(fx.data_root, "pa") == [] and allergy_log.standing(fx.data_root, "pa").to_settle == 0


@pytest.mark.parametrize("version", [1, 6, 10])
def test_a_severity_an_older_version_attached_to_the_wrong_reaction_never_prints_as_known(fx, version):
    _older(fx, [OLD_PENICILLIN], PENICILLIN, version=version)
    for rebuild in (True, False):
        assert _rows(_printed(fx, rebuild=rebuild)) == [("Penicillin" + MARK, RIGHT, "")]
    assert _db(fx) == [("Penicillin", RIGHT, None, "suspected")]  # search, query and context read it so
    with pytest.raises(UserError, match="waits for you"):
        _act(fx, "none")


def test_the_file_s_words_print_once_they_are_picked_and_undo_asks_again(fx):
    _older(fx, [OLD_PENICILLIN], PENICILLIN)
    assert _settle(fx, "file") == "allergy_import_settled"
    assert _rows(_printed(fx)) == [("Penicillin", RIGHT, "")] and not _imp(fx).waiting
    _lose(fx)  # the words picked are in the event
    assert ("Penicillin", RIGHT, "") in _rows(_printed(fx))
    assert _settle(fx, "undo") == "allergy_import_undone"
    assert _rows(_printed(fx)) == [("Penicillin" + MARK, "Hives; Anaphylaxis", "")]  # with no file, never the severity


def test_the_recorded_line_prints_once_it_is_kept(fx):
    _older(fx, [OLD_PENICILLIN], PENICILLIN)
    _settle(fx, "recorded")
    assert _rows(_printed(fx)) == [("Penicillin", "Hives; Anaphylaxis", "mild")]
    assert _db(fx) == [("Penicillin", "Hives; Anaphylaxis", "mild", None)]


@pytest.mark.parametrize("version", [6, 8])
def test_an_allergy_left_out_shows_beside_one_that_is_recorded(fx, version):
    _older(fx, [OLD_PEANUT], PEANUT, CODED, version=version)
    assert _rows(_printed(fx)) == [("Peanut", "Rash", "mild"), ("unnamed allergy (RxNorm 7980)" + MARK, "", "")]
    assert _db(fx)[1] == ("unnamed allergy (RxNorm 7980)", None, None, "suspected")
    (item,) = _imp(fx).waiting
    assert item.recorded is None and item.entry is not None
    _settle(fx, "leave_out")
    assert _rows(_printed(fx)) == [("Peanut", "Rash", "mild")]
    _settle(fx, "undo")
    _settle(fx, "file")
    assert _rows(_printed(fx)) == [("Peanut", "Rash", "mild"), ("unnamed allergy (RxNorm 7980)", "", "")]


def test_leaving_out_the_only_one_lets_the_person_say_none(fx):
    _older(fx, [], CODED, version=6)
    _settle(fx, "leave_out")
    _act(fx, "none")
    assert NKA in _printed(fx)
    _settle(fx, "undo")
    assert "NKA" not in _printed(fx) and allergy_log.standing(fx.data_root, "pa").to_settle == 1


def test_a_criticality_and_a_substance_beside_no_known_allergies_wait_too(fx):
    danger = {"code": {"text": "Latex"}, "criticality": "high", "reaction": [{"manifestation": [{"text": "Hives"}], "severity": "mild"}]}
    denied = {"code": {"coding": [{"system": SNOMED, "code": "716186003", "display": "No known allergy"}]}, "reaction": [{"substance": {"text": "Synthetic nut"}, "manifestation": [{"text": "Rash"}]}]}
    _older(fx, [{"substance": "Latex", "reaction": "Hives", "severity": "mild", "basis": "clinician"},
                {"substance": "No known allergy", "reaction": "Rash", "basis": "clinician"}], danger, denied)
    rows = _rows(_printed(fx))
    assert [r[0] for r in rows][0] == "Latex" + MARK and "criticality: high" in rows[0][1]
    assert any("Synthetic nut" in r[0] and MARK in r[0] for r in rows) and len(_imp(fx).waiting) == 2


def test_what_the_person_corrected_dropped_or_added_stays_theirs(fx):
    path = _older(fx, [OLD_PENICILLIN, OLD_PEANUT], PENICILLIN, PEANUT)
    _correct(fx, path, **{"allergy-0-reaction": "Hives and worse", "allergy-0-severity": "severe"})
    assert json.loads(path.read_text(encoding="utf-8"))["allergies"][0]["severity"] == "severe"
    assert _rows(_printed(fx)) == [("Peanut", "Rash", "mild"), ("Penicillin", "Hives and worse", "severe")]
    (item,) = _imp(fx).waiting  # asked about, unchanged until they choose
    assert item.theirs and item.recorded["reaction"] == "Hives and worse"
    _act(fx, "add", substance="Synthetic wool")
    _drop(fx, path)
    assert _rows(_printed(fx)) == [("Peanut", "Rash", "mild"), ("Synthetic wool", "", "")] and not _imp(fx).waiting


def test_a_corrected_line_with_the_old_severity_is_not_confirmed(fx):
    path = _older(fx, [OLD_PENICILLIN], PENICILLIN)
    _correct(fx, path, **{"allergy-0-reaction": "Hives and worse"})
    assert _rows(_printed(fx)) == [("Penicillin" + MARK, "Hives and worse", "mild")]
    _lose(fx)
    assert _rows(_printed(fx)) == [("Penicillin" + MARK, "Hives and worse", "mild")]


def test_a_correction_elsewhere_leaves_the_question(fx):
    path = _older(fx, [OLD_PENICILLIN, OLD_PEANUT], PENICILLIN, PEANUT)
    _correct(fx, path, **{"allergy-1-reaction": "Rash on the arms"})
    assert _rows(_printed(fx)) == [("Peanut", "Rash on the arms", "mild"), ("Penicillin" + MARK, RIGHT, "")]
    assert [i.theirs for i in _imp(fx).waiting] == [False, True]


def test_a_line_dropped_in_a_correction_or_before_the_update_does_not_come_back(fx):
    path = _older(fx, [OLD_PENICILLIN, OLD_PEANUT], PENICILLIN, PEANUT)
    _correct(fx, path, **{"allergy-0-drop": "on"})
    assert _rows(_printed(fx)) == [("Peanut", "Rash", "mild")] and not _imp(fx).waiting


def test_a_dropped_line_that_never_named_the_file_s_substance_is_asked_about(fx):
    named = {"code": {"text": "Drug allergy", "coding": [{"system": RXNORM, "code": "7980", "display": "penicillin G"}]}}
    path = _older(fx, [{"substance": "Drug allergy", "basis": "clinician", "rxcui": "7980"}], named)
    _drop(fx, path)
    assert _rows(_printed(fx)) == [("Drug allergy; penicillin G" + MARK, "", "")]
    _settle(fx, "leave_out")
    assert "penicillin" not in _printed(fx)


def test_a_drop_or_a_correction_after_the_choice_wins(fx):
    path = _older(fx, [OLD_PENICILLIN], PENICILLIN)
    _settle(fx, "file")
    _correct(fx, path, **{"allergy-0-reaction": "Hives, I am sure", "allergy-0-severity": "moderate"})
    assert _rows(_printed(fx)) == [("Penicillin", "Hives, I am sure", "moderate")]
    _drop(fx, path)
    assert "Penicillin" not in _printed(fx) and not _imp(fx).items


@pytest.mark.parametrize(("field", "value"), [("substance", "Penicillin V"), ("basis", "test"), ("reaction", "Hives and worse")])
def test_a_correction_of_another_part_after_the_choice_never_brings_the_old_severity_back_as_known(fx, field, value):
    path = _older(fx, [OLD_PENICILLIN], PENICILLIN)
    _settle(fx, "file")
    _correct(fx, path, **{f"allergy-0-{field}": value})
    for _ in range(2):
        (row,) = _rows(_printed(fx))
        assert row[0].endswith(MARK) and len(_imp(fx).waiting) == 1
        _lose(fx) if (fx.data_root / "imports" / "pa" / "fhir").exists() else None
    assert _imp(fx).gone


@pytest.mark.parametrize("old", [{"substance": "Penicillin "}, {"reaction": "Hives ; Anaphylaxis"}])
def test_a_dropped_line_with_the_spaces_the_first_versions_kept_does_not_come_back(fx, old):
    spaced = copy.deepcopy(PENICILLIN)
    if "substance" in old:
        spaced["code"]["text"] = "Penicillin "
    else:
        spaced["reaction"][0]["manifestation"][0]["text"] = "Hives "
    path = _older(fx, [OLD_PENICILLIN | old, OLD_PEANUT], spaced, PEANUT, version=6)
    _correct(fx, path, **{"allergy-0-drop": "on"})
    assert _rows(_printed(fx)) == [("Peanut", "Rash", "mild")] and not _imp(fx).waiting


def test_a_line_renamed_and_then_dropped_does_not_come_back(fx):
    path = _older(fx, [OLD_PENICILLIN], PENICILLIN)
    _correct(fx, path, **{"allergy-0-substance": "Amoxicillin"})
    assert _rows(_printed(fx)) == [("Amoxicillin" + MARK, "Hives; Anaphylaxis", "mild")]
    _drop(fx, path)
    html = _printed(fx)
    assert "enicillin" not in html and WARNING not in html and not _imp(fx).items


TWIN = {"code": {"text": "Penicillin"}, "reaction": [{"manifestation": [{"text": "Rash"}], "severity": "mild"}, {"manifestation": [{"text": "Shock"}], "severity": "severe"}]}
MASKED = [OLD_PENICILLIN | {"reaction": "[X] Hives; Anaphylaxis"}, OLD_PENICILLIN | {"reaction": "[X] Rash; Shock"}]  # the privacy list changed since


def test_an_answer_never_moves_to_another_line_of_the_same_name(fx):
    path = _older(fx, MASKED, PENICILLIN, TWIN)
    assert [i.recorded["reaction"] for i in _imp(fx).waiting] == ["[X] Hives; Anaphylaxis", "[X] Rash; Shock"]  # none was touched, so their order tells
    _settle(fx, "recorded")
    _correct(fx, path, **{"allergy-0-drop": "on"})
    html = _printed(fx)
    assert _rows(html) == [("Penicillin" + MARK, "[X] Rash; Shock", "")] and WARNING in html
    (item, alone) = _imp(fx).waiting  # the dropped line's allergy was answered for; which line the other one is, nobody can tell
    assert item.withheld and item.file["reaction"].startswith("Rash (mild)") and alone.entry is None


@pytest.mark.parametrize("how", ["drop", "correction", "renamed"])
@pytest.mark.parametrize("row", [0, 1])
def test_an_allergy_that_two_lines_may_be_is_asked_about_and_never_taken_as_dropped(fx, how, row):
    path = _older(fx, MASKED, PENICILLIN, TWIN)
    if how == "drop":
        _drop(fx, path, row)
        assert [r[0] for r in _rows(_printed(fx))] == ["Penicillin" + MARK]  # the file still holds both lines, in the order of its allergies
        assert WARNING not in _printed(fx) and len(_imp(fx).waiting) == 1
        return
    _correct(fx, path, **({f"allergy-{row}-drop": "on"} if how == "correction" else {f"allergy-{row}-substance": "Synthetic other"}))
    assert WARNING in _printed(fx)
    assert [i.file["reaction"].split(" ")[0] for i in _imp(fx).waiting if i.withheld] == ["Hives", "Rash"]
    assert not [r for r in _rows(_printed(fx)) if not r[0].endswith(MARK)]


@pytest.mark.parametrize("rows", [[OLD_PENICILLIN | {"reaction": "Hives, in my words"}, OLD_PEANUT], [OLD_PEANUT]])
def test_a_correction_with_no_entry_here_is_never_taken_as_the_importer_s(fx, rows):
    _older(fx, rows, PENICILLIN, PEANUT, revision=2)  # its entry isn't synced yet, or is from before row keys
    html = _printed(fx)
    theirs = [("Penicillin" + MARK, "Hives, in my words", "mild")] if len(rows) == 2 else []
    assert _rows(html) == [("Peanut", "Rash", "mild"), *theirs]
    assert _imp(fx).waiting and (WARNING in html) == (not theirs)


def test_lines_out_of_the_file_s_order_are_no_match(fx):
    _older(fx, [MASKED[1], OLD_PEANUT | {"reaction": "[X] Rash"}, OLD_PENICILLIN], PENICILLIN, TWIN, PEANUT)
    items = _imp(fx).waiting
    assert [i.recorded["reaction"] if i.recorded else i.loose for i in items] == ["Hives; Anaphylaxis", True, True, "[X] Rash; Shock", "[X] Rash"]
    assert not any(i.withheld for i in items) and all(r[0].endswith(MARK) for r in _rows(_printed(fx)))


def test_a_line_that_a_correction_elsewhere_only_tidied_is_not_taken_as_theirs(fx):
    spaced = copy.deepcopy(PENICILLIN) | {"code": {"text": "Penicillin "}}
    path = _older(fx, [OLD_PENICILLIN | {"substance": "Penicillin ", "reaction": "[X] Hives", "severity": None}, OLD_PEANUT], spaced, PEANUT, version=6)
    _correct(fx, path, **{"allergy-1-reaction": "Rash on the arms"})
    assert _rows(_printed(fx)) == [("Peanut", "Rash on the arms", "mild"), ("Penicillin" + MARK, "[X] Hives", "")]


@pytest.mark.parametrize("gone", [False, True])
@pytest.mark.parametrize("how", ["no entry here", "tidied"])
def test_a_line_that_matches_nothing_waits_after_a_correction_even_with_no_severity(fx, how, gone):
    """The first version took in an allergy that the file rules out."""
    ruled_out = {"code": {"text": "Synthetic latex "}, "verificationStatus": {"coding": [{"code": "refuted"}]}}
    path = _older(fx, [{"substance": "Synthetic latex" + " " * (how == "tidied"), "basis": "clinician"}, OLD_PEANUT], ruled_out, PEANUT, version=1, **({"revision": 2} if how != "tidied" else {}))
    if how == "tidied":
        _correct(fx, path, **{"allergy-1-reaction": "Rash on the arms", "allergy-1-severity": "severe"})
    if gone:
        _lose(fx)
        imp = _imp(fx)
        assert "Synthetic latex" in [r["substance"] for r in imp.unsure_rows]
    assert ("Synthetic latex" + MARK, "", "") in _rows(_printed(fx))
    if gone:
        _act(fx, "settle", doc_id=imp.doc_id, seen=imp.key, choice="recorded")
    else:
        _settle(fx, "recorded", [i.entry for i in _imp(fx).waiting].index(None))

    def answered():
        imp = _imp(fx)
        return ("Synthetic latex", "", "") in _rows(_printed(fx)) and not imp.unchecked and all(i.recorded["substance"] == "Peanut" for i in imp.waiting)

    assert answered()
    _correct(fx, path, **{"allergy-1-reaction": "Rash on the legs"})
    assert answered()  # another correction doesn't ask again


def test_a_picked_answer_stands_when_the_other_of_two_same_lines_is_dropped(fx):
    path = _older(fx, [OLD_PENICILLIN, OLD_PENICILLIN], PENICILLIN, PENICILLIN)
    _settle(fx, "file")
    _settle(fx, "file")
    _correct(fx, path, **{"allergy-0-drop": "on"})  # the second line's key counts from the first
    assert not _imp(fx).waiting and _rows(_printed(fx)) == [("Penicillin", RIGHT, "")]
    _lose(fx)
    assert not _imp(fx).waiting and ("Penicillin", RIGHT, "") in _rows(_printed(fx))


def test_the_file_s_words_can_be_picked_again_after_a_correction_when_the_file_is_gone(fx):
    path = _older(fx, [OLD_PENICILLIN], PENICILLIN)
    _settle(fx, "file")
    _correct(fx, path, **{"allergy-0-reaction": "Hives and worse"})
    _lose(fx)
    assert _imp(fx).waiting
    _settle(fx, "file")
    assert not _imp(fx).waiting and _rows(_printed(fx)) == [("Penicillin", RIGHT, "")]
    _settle(fx, "undo")
    assert ("Penicillin", RIGHT, "") not in _rows(_printed(fx))


def test_a_line_that_waits_by_itself_is_not_also_in_the_list_for_a_file_that_is_gone(fx):
    path = _older(fx, [OLD_PENICILLIN, OLD_PEANUT], PENICILLIN, PEANUT)
    _settle(fx, "file")
    _correct(fx, path, **{"allergy-0-reaction": "Hives and worse", "allergy-0-severity": ""})
    _lose(fx)
    imp = _imp(fx)
    assert [i.row for i in imp.waiting] == [0] and [r["substance"] for r in imp.unsure_rows] == ["Peanut"]
    _settle(fx, "recorded")
    imp = _imp(fx)
    _act(fx, "settle", doc_id=imp.doc_id, seen=imp.key, choice="recorded")
    assert not _imp(fx).waiting and not _imp(fx).unchecked
    assert _rows(_printed(fx)) == [("Peanut", "Rash", "mild"), ("Penicillin", "Hives and worse", "")]


def test_a_dropped_line_that_cannot_be_traced_is_asked_about_and_not_printed(fx):
    path = _older(fx, [OLD_PENICILLIN | {"reaction": "[X]; Anaphylaxis"}, OLD_PEANUT], PENICILLIN, PEANUT)  # the privacy list changed since
    _correct(fx, path, **{"allergy-0-drop": "on"})
    html = _printed(fx)
    assert _rows(html) == [("Peanut", "Rash", "mild")] and WARNING in html
    (item,) = _imp(fx).waiting
    assert item.withheld and item.file["substance"] == "Penicillin"
    _settle(fx, "leave_out")
    assert WARNING not in _printed(fx)
    _settle(fx, "undo")
    _settle(fx, "file")
    html = _printed(fx)
    assert _rows(html) == [("Peanut", "Rash", "mild"), ("Penicillin", RIGHT, "")] and WARNING not in html


@pytest.mark.parametrize("change", [{"drop": "on"}, {"label": "Allergy to penicillin"}])
def test_a_wordless_condition_the_person_dropped_or_renamed_is_no_new_allergy(fx, change):
    _bundle(fx, PEANUT, conditions=[{"code": {"coding": [{"system": "http://hl7.org/fhir/sid/icd-10-cm", "code": "Z88.0"}]}}])
    fhir.run_import(fx.data_root, "desktop", today="2026-11-30")
    (path,) = [p for p in (fx.data_root / "verified" / "pa").glob("[0-9a-f]*.json") if json.loads(p.read_text(encoding="utf-8")).get("source_kind") == "fhir"]
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | {"extractor_version": "fhir-import-10"}), encoding="utf-8")
    assert not _imp(fx).waiting
    _correct(fx, path, **{f"cond-0-{k}": v for k, v in change.items()})
    assert not _imp(fx).items and "Z88.0" not in _printed(fx)


def test_a_line_that_no_allergy_in_the_file_fits_waits_without_its_severity(fx):
    _older(fx, [OLD_PEANUT, OLD_PENICILLIN | {"substance": "Synthetic other"}], PEANUT)
    assert _rows(_printed(fx)) == [("Peanut", "Rash", "mild"), ("Synthetic other" + MARK, "Hives; Anaphylaxis", "")]
    _settle(fx, "recorded")
    assert _rows(_printed(fx))[1] == ("Synthetic other", "Hives; Anaphylaxis", "mild")


def test_a_file_that_is_gone_is_said_to_be_unchecked(fx):
    _older(fx, [OLD_PENICILLIN], PENICILLIN)
    _lose(fx)
    html = _printed(fx)
    assert WARNING in html and _rows(html) == [("Penicillin" + MARK, "Hives; Anaphylaxis", "")]
    imp = _imp(fx)
    assert imp.unchecked and not imp.waiting
    form = {"doc_id": imp.doc_id, "seen": imp.key}
    _act(fx, "settle", choice="recorded", **form)
    html = _printed(fx)
    assert WARNING not in html and _rows(html) == [("Penicillin", "Hives; Anaphylaxis", "mild")]
    _act(fx, "settle", choice="undo", **form)
    assert WARNING in _printed(fx)


@pytest.mark.parametrize("said", ["checked", "none"])
def test_a_line_restored_after_the_file_was_checked_is_asked_about(fx, said):
    path = _older(fx, [OLD_PENICILLIN, OLD_PEANUT] if said == "checked" else [OLD_PENICILLIN], PENICILLIN, PEANUT)
    _drop(fx, path)
    _lose(fx)
    imp = _imp(fx)
    _act(fx, "settle", doc_id=imp.doc_id, seen=imp.key, choice="recorded") if said == "checked" else _act(fx, "none")
    peanut = [("Peanut", "Rash", "mild")] if said == "checked" else []
    assert not _imp(fx).unchecked and (_rows(_printed(fx)) == peanut if peanut else NKA in _printed(fx))
    _restore(fx, path)
    html = _printed(fx)
    assert _rows(html) == [*peanut, ("Penicillin" + MARK, "Hives; Anaphylaxis", "")]
    assert (WARNING in html) == (said == "none")  # a line that comes back ends "No known allergies", and with it what that answer covered
    imp = _imp(fx)
    assert imp.unchecked and [r["substance"] for r in imp.unsure_rows] == ["Penicillin"]
    _act(fx, "settle", doc_id=imp.doc_id, seen=imp.key, choice="recorded")
    assert _rows(_printed(fx)) == [*peanut, ("Penicillin", "Hives; Anaphylaxis", "mild")] and not _imp(fx).unchecked
    _correct(fx, path, **{"allergy-0-reaction": "Hives and worse"})
    assert ("Penicillin", "Hives and worse", "mild") in _rows(_printed(fx))  # they checked that severity


def test_a_file_that_is_gone_with_nothing_recorded_never_reads_as_not_recorded(fx):
    _older(fx, [], CODED, version=6)
    _lose(fx)
    assert NOT_CONFIRMED in _printed(fx)
    _act(fx, "add", substance="Synthetic latex")
    assert WARNING in _printed(fx)


def test_a_page_from_before_a_change_settles_nothing(fx):
    path = _older(fx, [OLD_PENICILLIN], PENICILLIN)
    (item,) = _imp(fx).waiting
    _correct(fx, path, **{"allergy-0-reaction": "Hives and worse"})
    for form in ({"seen": item.key, "choice": "file"}, {"seen": "0" * 16, "choice": "file"}, {"choice": "file"}, {"seen": _imp(fx).waiting[0].key, "choice": "undo"}):
        with pytest.raises(UserError, match="changed since it was loaded"):
            _act(fx, "settle", doc_id=path.stem, **form)
    with pytest.raises(UserError, match="choose one"):
        _act(fx, "settle", doc_id=path.stem, seen=_imp(fx).waiting[0].key, choice="leave_out")
    assert not list(events.read(fx.data_root, (older_imports.KIND,), "pa"))


def test_an_event_that_is_not_whole_settles_nothing(fx):
    path = _older(fx, [OLD_PENICILLIN], PENICILLIN)
    entry = _imp(fx).waiting[0].entry
    for bad in ({"action": "file"}, {"action": "file", "read": {"substance": 3}}, {"action": "other"}, {"action": "file", "read": ["x"]}):
        events.append(fx.data_root, "pa", "desktop", events.new(older_imports.KIND, doc_id=path.stem, entry=entry, **bad))
    assert len(_imp(fx).waiting) == 1 and MARK in _printed(fx)


def test_the_set_view_a_saved_brief_and_the_agents_view_say_the_same(fx, monkeypatch):
    _older(fx, [OLD_PENICILLIN], PENICILLIN)
    run_rebuild(fx.ctx, fx.cfg)
    monkeypatch.setattr(brief, "html_to_pdf", lambda html, out, *a, **k: out.write_bytes(b"%PDF-1.4 synthetic"))
    for view in ("printed", "set"):
        data = brief.current(fx.data_root, fx.ctx.cache_db, "pa", DAY, view=view)
        assert _rows(brief.render_html(data)) == [("Penicillin" + MARK, RIGHT, "")]
    live = json.loads(brief_agent.show(fx.data_root, fx.ctx.cache_db, "pa"))
    (row,) = live["sections"]["allergies"]["rows"]
    assert (row["reaction"], row.get("severity"), row["certainty"]) == (RIGHT, None, "suspected")


def _saved_before_the_update(fx):
    """A brief as an older version saved it, with the older importer's line."""
    run_rebuild(fx.ctx, fx.cfg)
    data = brief.current(fx.data_root, fx.ctx.cache_db, "pa", DAY)
    listed = data["sections"]["allergies"]
    del listed["unchecked"]
    listed["rows"][0] |= {"reaction": "Hives; Anaphylaxis", "severity": "mild", "certainty": None}
    folder = brief.export_dir(fx.data_root, "pa", DAY)
    folder.mkdir(parents=True)
    (folder / brief.INPUT).write_text(json.dumps(data), encoding="utf-8")
    (folder / brief.PDF).write_bytes(b"%PDF-1.4 synthetic")


@pytest.mark.parametrize("after", ["nothing", "file", "drop", "correct"])
def test_a_brief_saved_before_the_update_is_marked_whatever_the_person_did_since(fx, client, after):
    path = _older(fx, [OLD_PENICILLIN], PENICILLIN)
    _saved_before_the_update(fx)
    if after == "file":
        _settle(fx, "file")
    elif after == "drop":
        _drop(fx, path)
    elif after == "correct":
        _correct(fx, path, **{"allergy-0-reaction": RIGHT, "allergy-0-severity": ""})
    listed = json.loads(brief_agent.show(fx.data_root, fx.ctx.cache_db, "pa", day=DAY))["sections"]["allergies"]
    (row,) = listed["rows"]
    assert (row["reaction"], row["severity"], row["certainty"], listed["unchecked"]) == ("Hives; Anaphylaxis", None, "suspected", True)
    assert "saved before Diagnoser checked its allergies" in client.get(f"/briefs/pa/{DAY}").text


def test_the_context_says_that_an_allergy_may_be_missing(fx):
    _older(fx, [OLD_PENICILLIN], PENICILLIN)
    issue = "is-00000000000000a1"
    events.append(fx.data_root, "pa", "desktop", events.new(issues.REPORTED, issue_id=issue, issue="Zindle"))
    for gone in (False, True):
        if gone:
            _lose(fx)
        run_rebuild(fx.ctx, fx.cfg)
        conn = sqlite3.connect(f"file:{fx.ctx.cache_db.as_posix()}?mode=ro", uri=True)
        try:
            pid, _profile = evidence.find_issue(conn, issue)
            bundle = evidence.build(conn, fx.data_root, pid, "pa", issue, DAY)
        finally:
            conn.close()
        (row,) = [r for r in bundle["allergies"] if r["substance"] == "Penicillin"]
        assert row["certainty"] == "suspected" and not row.get("severity")
        assert bundle.get("allergies_unchecked") == (evidence.ALLERGIES_UNCHECKED if gone else None)


def test_a_saved_brief_that_leaves_the_allergies_out_has_no_notice(fx, client):
    _older(fx, [OLD_PENICILLIN], PENICILLIN)
    _saved_before_the_update(fx)
    path = brief.export_dir(fx.data_root, "pa", DAY) / brief.INPUT
    data = json.loads(path.read_text(encoding="utf-8"))
    data["hidden"], data["sections"]["allergies"] = ["allergies"], {"rows": [], "hidden": True}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert "saved before Diagnoser" not in client.get(f"/briefs/pa/{DAY}").text
    assert "unchecked" not in json.loads(brief_agent.show(fx.data_root, fx.ctx.cache_db, "pa", day=DAY))["sections"]["allergies"]


def test_a_brief_saved_since_is_shown_as_it_is(fx, client):
    _older(fx, [OLD_PENICILLIN], PENICILLIN)
    _saved_before_the_update(fx)
    path = brief.export_dir(fx.data_root, "pa", DAY) / brief.INPUT
    path.write_text(json.dumps(brief.current(fx.data_root, fx.ctx.cache_db, "pa", DAY)), encoding="utf-8")
    listed = json.loads(brief_agent.show(fx.data_root, fx.ctx.cache_db, "pa", day=DAY))["sections"]["allergies"]
    assert listed["rows"][0]["reaction"] == RIGHT and not listed["unchecked"]
    assert "saved before Diagnoser" not in client.get(f"/briefs/pa/{DAY}").text


def test_importing_the_file_again_says_that_it_is_in_and_where_to_look(fx):
    _older(fx, [OLD_PENICILLIN], PENICILLIN)
    _bundle(fx, PENICILLIN)
    rep = fhir.run_import(fx.data_root, "desktop", today="2026-12-01")
    assert (rep.imported, rep.already) == (0, 1)
    said = fhir.summary(rep)
    assert "already in, so nothing was added" in said and "open Briefs and look under Allergies" in said and "health-records.json" not in said
    _settle(fx, "file")
    _bundle(fx, PENICILLIN)
    said = fhir.summary(fhir.run_import(fx.data_root, "desktop", today="2026-12-02"))
    assert "already in" in said and "open Briefs" not in said


def test_a_file_that_comes_back_is_compared(fx):
    _older(fx, [OLD_PENICILLIN], PENICILLIN)
    _lose(fx)
    imp = _imp(fx)
    _act(fx, "settle", doc_id=imp.doc_id, seen=imp.key, choice="recorded")
    _bundle(fx, PENICILLIN)
    assert fhir.run_import(fx.data_root, "desktop", today="2026-12-01").to_check == {"pa": 1}
    assert _rows(_printed(fx)) == [("Penicillin", "Hives; Anaphylaxis", "mild")]  # they checked that line: it stands until they choose
    assert _imp(fx).waiting and allergy_log.standing(fx.data_root, "pa").to_settle == 1


def test_many_imports_are_each_read_once(fx, monkeypatch):
    path = _older(fx, [OLD_PENICILLIN], PENICILLIN)
    rec, reads = json.loads(path.read_text(encoding="utf-8")), []
    for n in range(150):
        data = json.dumps({"resourceType": "Bundle", "entry": [{"resource": {"resourceType": "AllergyIntolerance", "id": str(n)} | PENICILLIN}]}).encode()
        sha = hashlib.sha256(data).hexdigest()
        folder = fx.data_root / "imports" / "pa" / "fhir" / f"2026-11-01-{sha[:8]}"
        folder.mkdir()
        (folder / "records.json").write_bytes(data)
        (path.parent / f"{sha[:16]}.json").write_text(json.dumps(rec | {"doc_id": sha[:16]}), encoding="utf-8")
    real = fhir._resources
    monkeypatch.setattr(fhir, "_resources", lambda bundle: (reads.append(1), real(bundle))[1])
    for _ in range(2):
        assert len(older_imports.load(fx.data_root, "pa")) == 151
    assert len(reads) == 151


# ---- the page ------------------------------------------------------------------------------


@pytest.fixture
def client(fx):
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real")
    c = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    assert c.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return c


def _box(client, url="/briefs?profile=pa"):
    return client.get(url).text.split('<section id="allergies">')[1].split("</section>")[0]


def _press(client, label):
    """The button on the page as it stands now."""
    form = next(f for f in re.findall(r"<form.*?</form>", _box(client), re.S) if f">{label}</button>" in f)
    data = dict(re.findall(r'name="(\w+)" value="([^"]*)"', form))
    return client.post("/briefs/pa/allergies", data=data, headers=POST)


def test_the_page_shows_both_lines_and_each_press_settles_one(fx, client):
    _older(fx, [OLD_PENICILLIN, OLD_PEANUT], PENICILLIN, PEANUT, CODED, version=6)
    run_rebuild(fx.ctx, fx.cfg)
    box = unescape(_box(client))
    assert "Check these against the imported file" in box and RIGHT in box and "Hives; Anaphylaxis" in box and "severity: mild" in box
    assert "The older version left it out" in box and box.count("Recorded:") == 2  # peanut reads the same, so it isn't asked about
    assert "check them on the Briefs page" in client.get("/briefs/pa/preview").text
    r = _press(client, "Use what the file says")
    assert r.headers["location"] == "/briefs?profile=pa&msg=allergy_import_settled#allergies"
    assert "The brief prints what you chose" in client.get(r.headers["location"]).text
    assert _press(client, "Add it").status_code == 303
    box = _box(client)
    assert "Check these against" not in box and "Checked against an imported file (2)" in box
    assert _db(fx) == [("Penicillin", RIGHT, None, None), ("Peanut", "Rash", "mild", None), ("unnamed allergy (RxNorm 7980)", None, None, None)]
    assert _press(client, "Undo").headers["location"].endswith("msg=allergy_import_undone#allergies")
    assert "Check these against" in _box(client)


def test_the_page_says_that_a_file_that_is_gone_could_not_be_checked(fx, client):
    _older(fx, [OLD_PENICILLIN], PENICILLIN)
    _lose(fx)
    run_rebuild(fx.ctx, fx.cfg)
    assert "couldn't be checked" in _box(client) and WARNING in client.get("/briefs/pa/preview").text
    assert _press(client, "I checked these allergies").status_code == 303
    assert "couldn't be checked" not in _box(client) and WARNING not in client.get("/briefs/pa/preview").text


def test_an_allergy_shown_above_is_not_said_to_be_missing(fx, client):
    """The only line of the file waits by itself, so nothing is left for the list of a file that is gone."""
    path = _older(fx, [OLD_PENICILLIN], PENICILLIN)
    _settle(fx, "file")
    _correct(fx, path, **{"allergy-0-reaction": "Hives and worse", "allergy-0-severity": ""})
    _lose(fx)
    assert _imp(fx).waiting and not _imp(fx).unsure_rows
    box = " ".join(unescape(re.sub(r"<[^>]+>", " ", _box(client))).split())
    said = "No other allergy that needs checking was recorded from it, but the file may hold one."
    assert box.index("Recorded: Penicillin") < box.index(said) and "No allergy that needs checking" not in box


def test_a_lost_file_with_no_allergy_recorded_names_no_other(fx, client):
    _older(fx, [], PENICILLIN)
    _lose(fx)
    _act(fx, "add", substance="Synthetic wool")  # else the page asks "Any allergies?" instead
    assert not _imp(fx).waiting and not _imp(fx).unsure_rows
    box = " ".join(unescape(re.sub(r"<[^>]+>", " ", _box(client))).split())
    assert "No allergy that needs checking was recorded from it, but the file may hold one." in box and "No other allergy" not in box
