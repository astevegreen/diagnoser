"""Medicine lists, allergies, forms' questions and laboratory reports made up at random, in the layouts papers use: one read right gets no
mark, and in the same list with a single fact read wrong it is that medicine, or its own printed line, that is marked
(medicine_lines.py). Invented lists; a seed gives the same list each time."""

from __future__ import annotations

import random
from collections import Counter

import pytest
from test_medicine_lines import DENIALS, _allergy, _found, _med, _page, _result

from diagnoser import medicine_lines
from diagnoser.medicine_lines import NO_NEAR

NAMES = ("Metoprolol", "Methotrexate", "Folic acid", "Atorvastatin", "Levothyroxine", "Ramipril", "Norvasc", "Eliquis", "Zocor", "Metformin", "Insulin glargine", "Vitamin D3",
         "Warfarin", "Januvia", "Omeprazole", "Fish oil", "Calcium carbonate", "Sertraline", "Synthroid", "Magnesium")
STRENGTHS = ("2.5 mg", "5 mg", "10 mg", "15 mg", "25 mg", "50 mg", "100 mg", "1,000 mg", "25 mcg", "75 mcg", "0.125 mg")
COUNTS = (("1 tablet", "one tablet"), ("2 tablets", "two tablets"), ("1/2 tablet", "half a tablet"), ("1½ tablets", "1.5 tablets"), ("3 tablets", "3 tablets"), ("2 1/2 tablets", "2½ tablets"))
ONE_AND_A_HALF = ("1½ tablets", "1 1/2 tablets", "1 and 1/2 tablets", "1 & 1/2 tablets", "1-1/2 tablets", "one and one-half tablets", "one and a half tablets")
# As printed, and as a reader may write it. No two of them say the same.
OFTEN = (("daily", "once daily"), ("weekly", "once a week"), ("twice daily", "BID"), ("three times a day", "TID"), ("every other day", "every other day"), ("every 8 hours", "q8h"),
         ("in the morning", "in the morning"), ("at bedtime", "at night"), ("at 8:00 and 20:00", "at 8 am and 8 pm"), ("once monthly", "monthly"), ("as needed", "PRN"))
COLUMNS = ((("Morning", "in the morning"), ("Noon", "at noon"), ("Evening", "in the evening"), ("Bedtime", "at bedtime")),
           (("Morgens", "morgens"), ("Mittags", "mittags"), ("Abends", "abends"), ("Nachts", "nachts")),
           (("8:00", "8 am"), ("12:00", "at 12:00"), ("18:00", "6 pm"), ("22:00", "22:00")))
LAYOUTS = ("one line", "two on a line", "table", "time columns", "split lines", "sentences", "directions above", "group headings", "odd directions above", "labels")
# A time over a group of names, as printed, and as a reader may write it.
GROUPS = (("Once daily", "once daily"), ("Twice daily", "BID"), ("Every morning", "in the morning"), ("At bedtime", "at bedtime"), ("As needed", "PRN"), ("Weekly", "once a week"),
          ("In the evening", "in the evening"), ("Take three times a day", "TID"), ("8 am", "at 8:00 am"), ("At noon", "midday"))
NO_TIME = ("USE AS DIRECTED", "TAKE WITH FOOD", "Take as directed", "Apply thinly to the skin", "BY MOUTH AS DIRECTED")
LEAD_INS = ("Take {}", "TAKE {} BY MOUTH", "take {}", "Sig: take {}", "Please take {}", "May take {}", "You may take {}", "Directions: Take {} with food", "By mouth {}", "Take {} for your heart")


def _list(rng: random.Random, layout: str):
    """(printed lines, [{name, strength, count, often}]), each fact as (printed, read)."""
    n = rng.randint(2, 5) if layout != "two on a line" else rng.choice((2, 4))
    meds = [{"name": (name, name), "strength": (s := rng.choice(STRENGTHS), s.replace(",", "")), "count": rng.choice(COUNTS) if rng.random() < 0.6 else None, "often": rng.choice(OFTEN)}
            for name in rng.sample(NAMES, n)]
    for m in meds:
        if m["count"] and m["count"][1] == "1.5 tablets":
            m["count"] = (rng.choice(ONE_AND_A_HALF), rng.choice(("1.5 tablets", *ONE_AND_A_HALF)))
    lines: list = ["Example Clinic", ""]
    if layout == "time columns":
        heads = rng.choice(COLUMNS)
        lines += [("Medication", *(h for h, _ in heads))]
        for m in meds:
            m["count"], m["often"] = None, None
            m["at"] = sorted(rng.sample(range(4), rng.randint(1, 3)))
            m["heads"], m["much"] = heads, rng.choice(("1", "2", "x", "1/2"))
            empty = rng.choice(("", "0", "-")) if m["much"] != "x" else ""
            lines.append((f"{m['name'][0]} {m['strength'][0]}", *(m["much"] if k in m["at"] else empty for k in range(4))))
        return lines, meds
    if layout == "group headings":
        groups = rng.sample(GROUPS, rng.randint(1, min(3, n)))
        sign = rng.choice((":", ""))
        own = rng.random() < 0.4  # a direction with the count under each name
        lines += rng.choice(([], ["Medications"]))
        for k, (printed, read) in enumerate(groups):
            lines.append(printed + sign)
            for m in meds[k::len(groups)]:
                m["often"] = (printed, read)
                m["count"] = m["count"] or (COUNTS[0] if own else None)
                lines += [f"{m['name'][0]} {m['strength'][0]}", f"Take {m['count'][0]}"] if own else [" ".join([m["name"][0], m["strength"][0], *(m["count"] or ())[:1]])]
        meds[:] = [m for k in range(len(groups)) for m in meds[k::len(groups)]]
        return lines, meds
    if layout == "odd directions above":
        rng.choice(meds).update(count=None, often=None)
    how = [" ".join(m[k][0] for k in ("count", "often") if m[k]) for m in meds]
    if layout == "odd directions above":
        for m, h in zip(meds, how, strict=False):
            lines += [rng.choice(LEAD_INS).format(h) if h else rng.choice(NO_TIME), f"{m['name'][0]} {m['strength'][0]} tab"]
    elif layout == "labels":
        above, title, label = rng.random() < 0.5, rng.choice(("Medicine", "Name", "Drug name")), rng.choice(("How to take", "Directions", "Dose", "Instructions"))
        for m, h in zip(meds, how, strict=False):
            pair = [f"{title}: {m['name'][0]} {m['strength'][0]}", f"{label}: {h}"]
            lines += pair[::-1] if above else pair
    elif layout == "table":
        lines += [("Medication", "Strength", "How to take it")] + [(m["name"][0], m["strength"][0], h) for m, h in zip(meds, how, strict=False)]
    elif layout == "split lines":
        lines += ["Current medications"]
        for m, h in zip(meds, how, strict=False):
            lines += [f"{m['name'][0]} {m['strength'][0]}", f"Take {h}"]
    elif layout == "directions above":
        extra = rng.choice(((), ("Qty: 60  Refills: 2",), ("Qty: 30", ""), ("",)))
        lines += rng.choice(([], ["Medications"]))
        for m, h in zip(meds, how, strict=False):
            lines += [f"Take {h}", f"{m['name'][0]} {m['strength'][0]} tab", *extra]
    elif layout == "two on a line":
        parts = [f"{m['name'][0]} {m['strength'][0]} {h}" for m, h in zip(meds, how, strict=False)]
        lines += ["Medications"] if rng.random() < 0.7 else []
        for a, b in zip(parts[::2], parts[1::2], strict=False):
            lines.append(rng.choice((f"{a}, {b}", f"{a} and {b}", f"{a} / {b}", f"{a}; {b}", f"{a} + {b}", (a, "", "", b))))
    elif layout == "sentences":
        lines += [f"{rng.choice(('He takes', 'She is on', 'Please continue'))} {m['name'][0]} {m['strength'][0]} {h}." for m, h in zip(meds, how, strict=False)]
    else:
        lines += [rng.choice(("Medications", "Current medications:", "MEDICATION LIST"))] + [f"{m['name'][0]} {m['strength'][0]} {h}" for m, h in zip(meds, how, strict=False)]
    return lines, meds


def _read(meds: list[dict]) -> list[dict]:
    out = []
    for m in meds:
        sig = ", ".join(f"{m['much']} {m['heads'][k][1]}" if m["much"] != "x" else m["heads"][k][1] for k in m["at"]) if "at" in m else " ".join(m[k][1] for k in ("count", "often") if m.get(k))
        out.append(_med(f"{m['name'][1]} {m['strength'][1]}", sig or None))
    return out


def _misread(rng: random.Random, meds: list[dict], layout: str = "") -> str | None:
    """Reads one fact of the list otherwise, or leaves it out: what was done, or None where that says the same. Each medicine it
    was done to is noted as `wrong`."""
    before = [dict(m) for m in meds]
    if layout.endswith("directions above") and rng.random() < 0.3:  # each direction read with the medicine over it
        hows = [(m["count"], m["often"]) for m in meds]
        if len(set(hows)) < len(hows):
            return None
        for m, (count, often) in zip(meds, [*hows[1:], (None, None)], strict=False):
            m["count"], m["often"] = count, often
        done = "one line off"
    else:
        done = _one_wrong(rng, meds)
    for m, was in zip([m for was in before for m in meds if m["name"] == was["name"]], [was for was in before if any(m["name"] == was["name"] for m in meds)], strict=False):
        m["wrong"] = m != was
    return done


def _one_wrong(rng: random.Random, meds: list[dict]) -> str | None:
    m = rng.choice(meds)
    other = rng.choice([x for x in meds if x is not m])
    done = rng.choice(("strength", "a time", "a time dropped", "a line dropped") if "at" in m else
                      ("strength", "count", "how often", "how often dropped", "how often swapped", "count swapped", "a line dropped"))
    if done == "strength":
        m["strength"] = (m["strength"][0], rng.choice([s for s in STRENGTHS if s != m["strength"][0]]))
    elif done == "a line dropped":
        meds.remove(m)
    elif done == "a time":
        m["at"] = sorted({*m["at"][1:], rng.choice([k for k in range(4) if k not in m["at"]])})
    elif done == "a time dropped":
        m["at"] = m["at"][1:]
    elif done == "how often":
        m["often"] = rng.choice([o for o in OFTEN if not m["often"] or not all(medicine_lines._holds(medicine_lines.facts(o[1]), f) for f in medicine_lines.facts(m["often"][0]))])
    elif done == "how often dropped":
        if not m["often"]:
            return None
        m["often"] = None
    elif done == "how often swapped":
        if m["often"] == other["often"]:
            return None
        m["often"], other["often"] = other["often"], m["often"]
    elif done == "count":
        if not m["count"]:
            return None
        m["count"] = rng.choice([c for c in COUNTS if _much(c) != _much(m["count"])])
    elif not m["count"] or not other["count"] or _much(m["count"]) == _much(other["count"]):
        return None
    else:
        m["count"], other["count"] = other["count"], m["count"]
    return done


def _much(count: tuple[str, str]) -> str:
    return "1.5" if count[0] in ONE_AND_A_HALF else count[0]


def _seen(lines: list, meds: list[dict]) -> medicine_lines.Found:
    return medicine_lines.check_pages({"med_mentions": _read(meds), "allergies": []}, _page(*lines))


def _said_of_the_wrong_one(found: medicine_lines.Found, before: list[dict], meds: list[dict]) -> bool:
    """Whether what is marked is a row that was read wrong, or the line that prints it or the one left out."""
    wrong = {n for n, m in enumerate(meds) if m.get("wrong")}
    names = [m["name"][0] for m in meds if m.get("wrong")] + [m["name"][0] for m in before if m["name"] not in [x["name"] for x in meds]]
    return any(c.index in wrong for c in found.checks) or any(name in u["line"] for name in names for u in found.lines)


def _run(layout: str, seeds: range) -> Counter:
    ran = Counter()
    for seed in seeds:
        rng = random.Random(f"{layout} {seed}")
        lines, meds = _list(rng, layout)
        assert _seen(lines, meds) == medicine_lines.Found(), f"{layout} {seed}: read right"
        ran["read right"] += 1
        before = [dict(m) for m in meds]
        if done := _misread(rng, meds, layout):
            found = _seen(lines, meds)
            assert _said_of_the_wrong_one(found, before, meds) or found.unchecked, f"{layout} {seed}: {done}, and no mark on it in {lines} read as {_read(meds)}: {found}"
            ran["misread"] += 1
            ran["not double-checked"] += bool(found.unchecked) and done != "one line off"
            ran[done] += 1
    return ran


@pytest.mark.parametrize("layout", LAYOUTS)
def test_a_list_read_right_gets_no_mark_and_one_wrong_fact_does(layout):
    ran = _run(layout, range(250))
    assert ran["read right"] == 250 and ran["misread"] > 150 and ran["not double-checked"] <= 5
    assert not layout.endswith("directions above") or ran["one line off"] > 25


def test_a_random_form_of_questions_marks_and_quotes_the_right_answer():
    """Two questions on a line, or in the cells of a row, each with its answer."""
    for seed in range(300):
        rng = random.Random(f"form {seed}")
        no, yes, other = rng.sample(("Penicillin", "Latex", "Sulfa", "Peanut", "Codeine", "Aspirin", "Egg"), 3)
        ask = rng.choice((lambda what: f"Allergic to {what.lower()}?", lambda what: f"{what} allergy?", lambda what: f"{what} allergy:"))
        asked = [f"{ask(no)} {rng.choice(('No', 'NO', 'no'))}", f"{ask(yes)} {rng.choice(('Yes', 'YES'))}", rng.choice((f"{ask(other)} No", "Smoker? No", "Asthma? No"))]
        rng.shuffle(asked)
        lines = rng.choice(([" ".join(asked[:3])], [tuple(asked) if max(map(len, asked)) < 21 else "  ".join(asked)], [". ".join(asked) + "."], [f"{asked[0]}, {asked[1]}", asked[2]]))
        marks, quoted = _found(lines, allergies=[_allergy(yes)])
        assert (marks, quoted) == ([], []), (lines, yes)
        marks, quoted = _found(lines, allergies=[])
        assert not marks and len(quoted) == 1 and yes.lower() in quoted[0][0].lower(), (lines, yes, quoted)
        assert (0, NO_NEAR) not in _found(lines, allergies=[_allergy(yes), _allergy(no)])[0], lines


def test_an_allergy_left_out_of_a_random_list_is_quoted():
    for seed in range(200):
        rng = random.Random(f"allergies {seed}")
        those = rng.sample(("Penicillin", "Latex", "Sulfa", "Contrast dye", "Peanut", "Codeine", "Bee stings", "Eggs"), rng.randint(2, 4))
        sep = rng.choice((", ", "; ", " and "))
        lines = rng.choice((["Allergies", *those], [f"Allergies: {sep.join(those)}"], [f"She is allergic to {sep.join(those).lower()}."], [f"{t} allergy." for t in those]))
        read = [_allergy(t) for t in those]
        assert _found(lines, allergies=read) == ([], []), (lines, those)
        read.pop(rng.randrange(len(read)))
        assert _found(lines, allergies=read)[1], (lines, read)


def test_a_random_no_beside_an_allergy_is_about_the_allergy_only_where_the_line_cannot_be_cut():
    labels = ("Smoker", "Pregnant", "Tobacco use", "Fall risk", "Latex allergy", "Food allergies", "Pacemaker", "Special diet", "Diabetes")
    for seed in range(400):
        rng = random.Random(f"beside {seed}")
        what, other = rng.choice(("Penicillin", "Sulfa", "Codeine", "Peanut", "Latex")), rng.choice(("Aspirin", "Eggs"))
        label = rng.choice([x for x in labels if what not in x])
        sign = rng.choice((":", "?"))
        both = rng.random() < 0.3
        head = rng.choice(("Allergies: ", "Drug allergies: ", "ALLERGIES: ", "Allergies? Yes  "))
        no = f"{label}{sign} {rng.choice(('No', 'NO', 'None'))}"
        gap = rng.choice(("   ", "\t", " | ", "; ", ". ", " "))
        line = f"{head}{what}{', ' + other if both else ''}{gap}{no}"
        read = [_allergy(what), *([_allergy(other)] if both else [])]
        found = medicine_lines.check_text({"doc_type": "visit_note", "med_mentions": [], "allergies": read}, [line])
        marks = {c.index for c in found.checks if c.kind == NO_NEAR}
        assert not found.lines and (not marks if gap != " " else len(read) - 1 in marks), line
        assert all(b["line"] and b["word"] in ("no", "none") for b in found.beside) and len(found.beside) == len(marks)
        left = medicine_lines.check_text({"doc_type": "visit_note", "med_mentions": [], "allergies": []}, [line])
        assert not left.checks and any(what in u["line"] for u in left.lines), line


def test_a_plain_denial_is_marked_in_a_random_paper_and_quoted_nowhere():
    those = ("Penicillin", "Latex", "Sulfa", "Peanut", "Codeine", "Aspirin", "Trimethoprim")
    for seed in range(300):
        rng = random.Random(f"denied {seed}")
        no, yes = rng.sample(those, 2)
        denial = rng.choice(DENIALS).replace("latex", "eggs").replace("penicillin", no.lower()).replace("Penicillin", no)
        stated = rng.choice((f"She is allergic to {yes.lower()}.", f"{yes} allergy.", f"She has a {yes.lower()} allergy, which gave her hives."))
        lines, meds = _list(rng, rng.choice(("one line", "sentences")))
        lines += ["", *rng.sample((denial, stated), 2)]
        both, only = [_allergy(yes), _allergy(no)], [_allergy(yes)]
        assert _found(lines, _read(meds), only) == ([], []), (lines, "read right")
        assert _found(lines, _read(meds), both) == ([(1, NO_NEAR)], []), (lines, no)
        marks, quoted = _found(lines, _read(meds))
        assert not marks and [line for line, _missing in quoted] == [stated], (lines, "the stated one left out")


def test_a_random_laboratory_report_read_right_gets_no_mark():
    tests = [("Peanut IgE", "kU/L"), ("Cat dander IgE", "kU/L"), ("Latex IgE", "kU/L"), ("Penicillin G IgE", "kU/L"), ("Digoxin", "ng/mL"), ("Vancomycin", "mcg/mL"), ("Lithium", "mmol/L"),
             ("Glucose", "mg/dL"), ("Potassium", "mmol/L"), ("Vitamin D", "ng/mL"), ("Oxycodone", "")]
    how = {"headings_only": True, "doc_type": "lab_report"}
    for seed in range(300):
        rng = random.Random(f"report {seed}")
        rows = [(name, rng.choice(("<0.10", "0.35", "1.2", "15", "95", "4.1")) if unit else rng.choice(("Negative", "Positive")), unit) for name, unit in rng.sample(tests, rng.randint(2, 5))]
        screened = rng.random() < 0.3
        if screened:  # a drug screen, with its headings right above the results
            rows = [(name, rng.choice(("Negative", "Positive")), rng.choice(("", "50 ng/mL"))) for name in rng.sample(("Oxycodone", "Morphine", "Fentanyl", "Codeine", "Methadone", "Cocaine"), rng.randint(2, 4))]
        heads = tuple(rng.choice(named) for named in (("Drug", "Drug Name", "Medication", "Drug Class"), ("Screen", "Result", "Outcome", "Detected"), ("Cutoff", "Expected", "Confirmation", "Level")))
        notes = rng.sample(("Class 0: <0.10 Negative", "Class 1: 0.10-0.34 Low", "Performed at Example Laboratory", "Total IgE  45  kU/L", "Report date 01/02/2026", "Negative: less than 0.10 kU/L",
                            "* Reference range not established", "This test was developed by Example Laboratory."), rng.randint(0, 3))
        lines = ["Example Laboratory", *rng.choice(((), ("Medications: none",), ("Current medications: Not given", ""), ("Allergies: none known", ""))),
                 *rng.choice((("Allergens",), ("ALLERGY",), ("DRUGS",), ("Medications", ""), (("Allergen", "Result", "Class"),), (("Test", "Result", "Units"),), ("Therapeutic Drugs",))[:0 if screened else None] or ((heads,),)), *rows, *notes]
        read = [_result(*r) for r in rows]
        assert _found(lines, lab_results=read, **how) == ([], []), lines
        lines += ["", "Medications", "Ramipril 5 mg daily", "", "Allergies: codeine"]
        assert _found(lines, lab_results=read, **how) == ([], [("Ramipril 5 mg daily", ""), ("Allergies: codeine", "")]), lines
