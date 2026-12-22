"""The rules that read a phone "Quick note" into a draft check-in (quick_note.py)."""

import pytest

from diagnoser import history_form, quick_note
from diagnoser.quick_note import Draft, Issue

KNEE, HIP = Issue("is-knee", "Left knee pain"), Issue("is-hip", "Hip pain")
KNOWN = ["gardening", "a long drive", *dict.fromkeys(t for s in history_form.SYSTEMS for t in s.triggers)]
MEDS = ["Norco", "Vitamin D3"]


def _read(text, issues=(KNEE, HIP)):
    return quick_note.read(text, issues, KNOWN, MEDS)


@pytest.mark.parametrize("text, draft", [
    ("Knee 5/10 after stairs, took ibuprofen", Draft("is-knee", 5, "stairs", "ibuprofen")),
    ("knee 5/10 after stairs took ibuprofen", Draft("is-knee", 5, "stairs", "ibuprofen")),
    ("Left knee: 7 out of 10 after a long drive and stairs. Tried ice and rest.", Draft("is-knee", 7, "a long drive, stairs", "ice and rest")),
    ("HIPS five out of ten when running", Draft("is-hip", 5, "running", None)),
    ("hip pain is about 3/10 today\nused a heating pad", Draft("is-hip", 3, None, "a heating pad")),
    ("0/10 hip", Draft("is-hip", 0, None, None)),
    ("hip 10/10", Draft("is-hip", 10, None, None)),
    ("stayed in bed, everything heavy", Draft()),
    ("", Draft()),
])
def test_a_plain_note(text, draft):
    assert _read(text) == draft


@pytest.mark.parametrize("text, severity", [
    ("knee - 5/10", 5), ("knee (5/10)", 5), ("knee 5 / 10!", 5), ("knee pain at 4/10", 4), ("knee, 6/10", 6), ("knee 5/10 - after stairs", 5),
    ("not great, knee 5/10", 5), ("knee 5/10 due to stairs", 5), ("knee 5/10, took 2 ibuprofen", 5), ("knee 5/10, took 1/2 tablet", 5),
    ("knee 5/10, BP 120/80", 5), ("knee 5/10 used ice", 5), ("sharp 6/10 in the knee", 6), ("knee 5/10 felt swollen", 5), ("6/10 migraine-like knee pain", None),
    # negated, compared, or not about now
    ("knee not 5/10", None), ("knee isn't 5/10", None), ("knee isn’t even a 5/10", None), ("never 5/10 knee", None),
    ("knee less than 5/10", None), ("knee under 5/10", None), ("knee up to 5/10", None), ("knee was 5/10", None), ("knee used to be 5/10", None),
    ("knee 5/10 yesterday", None), ("knee 5/10?", None), ("knee maybe 5/10", None), ("goal 3/10 knee", None), ("down from 5/10", None),
    # more than one number
    ("knee 5/10 then 7/10", None), ("knee 5/10, hip 3/10", None), ("knee 4-5/10", None), ("knee 4 to 5/10", None), ("knee 4 or 5/10", None),
    ("knee 5/10 or 6", None), ("knee 5/10, now 3", None), ("knee 5/10-6/10", None), ("knee 5/10-6", None), ("knee 5/10 → 3", None),
    ("knee 5 out of 10, 6/10 later", None),
    # a date
    ("knee hurts since 5/10", None), ("knee flared on 5/10", None), ("MRI on 5/10", None), ("MRI 5/10 knee", None), ("MRI, 5/10", None), ("MRI: 5/10", None),
    ("knee started 5/10", None), ("5/10: knee sore", None), ("knee 5/10/26", None), ("knee 5/10/2026", None), ("knee worse after 5/10", None),
    ("Monday 5/10 knee sore", None), ("appointment 5/10", None), ("knee 5/10, off from 5/12", None), ("knee 05/10", None),
    # a dose or a count
    ("took 5/10 mg", None), ("knee 5/10 mg", None), ("knee 5/10mg", None), ("Norco 5/10 for knee", None), ("5/10 norco for knee", None),
    ("amlodipine 5/10", None), ("knee 5/10 percocet helped", None), ("percocet 5/10 for knee", None),
    ("Yesterday, knee 5/10", None), ("knee 5/10. That was yesterday", None), ("Not knee, 5/10", None), ("no migraine. 5/10", None),
    ("5/10, percocet", None), ("5/10, knee", 5), ("percocet, 5/10", None), ("knee: percocet, 5/10", None), ("knee sore, took percocet, 5/10", None), ("knee sore. Percocet. 5/10", None),
    ("knee sore\npercocet today\n5/10", None), ("percocet - 5/10", None), ("percocet (5/10)", None), ("percocet, 5 out of 10", None),
    ("knee sore, percocet; 5/10", None), ("percocet, but 5/10", None), ("percocet, knee 5/10", 5), ("gardening, 5/10", None), ("took ibuprofen 5/10", None), ("knee sore 5 out of 10 days", None), ("5 of 10 tablets left", None),
    # not a whole number from 0 to 10
    ("knee 5.5/10", None), ("knee 11/10", None), ("knee 15/10", None), ("knee 5/100", None), ("knee severity 5", None), ("knee 5/10.5", None),
])
def test_severity(text, severity):
    assert _read(text).severity == severity


@pytest.mark.parametrize("titles, text, hit", [
    (["Left knee pain", "Right knee pain"], "right knee 5/10", 1),
    (["Left knee pain", "Right knee pain"], "knee 5/10", None),
    (["Left knee pain", "Right knee pain"], "both knees 5/10", None),
    (["Left knee pain"], "right knee 5/10", None),
    (["Knee pain"], "right knee 5/10", 0),
    (["Knee pain", "Shoulder pain"], "knee and shoulder", None),
    (["Knee pain"], "knee fine, hip 6/10", None),
    (["Knee pain"], "not the knee today", None),
    (["Knee pain"], "not great, knee sore", 0),
    (["Elbow pain", "Tennis elbow"], "elbow sore", None),
    (["Elbow pain", "Tennis elbow"], "tennis elbow again", 1),
    (["Low back pain", "Upper back pain"], "lower back 4/10", 0),
    (["Low back pain"], "back 4/10", None),
    (["Chest pain", "Chest tightness"], "chest tightness 3/10", 1),
    (["Back pain"], "came back from work tired", None),
    (["Migraines"], "Migraine 6/10", 0),
    (["Pain"], "pain 6/10", None),  # a title of general words alone fits anything
    (["Knee pain", "Knee pain after surgery"], "knee 5/10", None),
    (["Raynaud's"], "raynaud’s bad", 0),
    (["Sjögren"], "sjogren flare", 0),
])
def test_the_issue(titles, text, hit):
    issues = [Issue(f"is-{n}", t) for n, t in enumerate(titles)]
    assert _read(text, issues).issue_id == (None if hit is None else f"is-{hit}")


def test_a_closed_issue_is_never_drafted_and_makes_its_twin_unsure():
    old = Issue("is-old", "Right knee pain", active=False)
    assert _read("right knee 5/10", [KNEE, old]).issue_id is None
    assert _read("knee 5/10", [KNEE, old]).issue_id is None
    assert _read("left knee 5/10", [KNEE, old]).issue_id == "is-knee"


@pytest.mark.parametrize("text, triggers", [
    ("knee sore after stairs and running", "stairs, running"), ("knee worse with stress", "stress"), ("hip bad after gardening", "gardening"),
    ("hip bad after long drive", "a long drive"), ("after stairs, stairs again", "stairs"),
    ("no pain after stairs", None), ("knee better after walking", None), ("knee didn't mind it after stairs", None),
    ("couldn't do stairs", None), ("stairs today", None), ("after lunch", None), ("knee sore after skipping stairs", None), ("was it from stairs?", None), ("took ibuprofen after stairs", None),
])
def test_triggers(text, triggers):
    assert _read(text).triggers == triggers


@pytest.mark.parametrize("text, treatment", [
    ("took ibuprofen 400 mg twice", "ibuprofen 400 mg twice"), ("I took ibuprofen and tried ice", "ibuprofen, ice"),
    ("took ibuprofen for the knee", "ibuprofen"), ("took ibuprofen and it helped", "ibuprofen"), ("took Norco but no change", "Norco"),
    ("didn't take ibuprofen", None), ("never tried ice", None), ("took nothing", None), ("took the stairs", None), ("tried to run", None),
    ("used to hurt", None), ("it took a while", None), ("my wife took ibuprofen", None), ("worse after I took ibuprofen", None),
    ("took ibuprofen?", None), ("should have used ice", None), ("took [redacted] pills", None), ("took off work", None), ("took kids to school", None), ("took", None),
])
def test_treatment(text, treatment):
    assert _read(text).treatment == treatment


def test_the_same_note_always_reads_the_same():
    text = "Knee 5/10 after stairs, took ibuprofen"
    assert len({_read(text) for _ in range(3)}) == 1
