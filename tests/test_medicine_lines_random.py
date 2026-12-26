"""Medicine lists made up at random, in the layouts papers use: one read right gets no mark, and the same one with a single
fact read wrong does (medicine_lines.py). Invented lists; a seed gives the same list each time."""

from __future__ import annotations

import random
from collections import Counter

import pytest
from test_medicine_lines import _allergy, _found, _med

NAMES = ("Metoprolol", "Methotrexate", "Folic acid", "Atorvastatin", "Levothyroxine", "Ramipril", "Norvasc", "Eliquis", "Zocor", "Metformin", "Insulin glargine", "Vitamin D3",
         "Warfarin", "Januvia", "Omeprazole", "Fish oil", "Calcium carbonate", "Sertraline", "Synthroid", "Magnesium")
STRENGTHS = ("2.5 mg", "5 mg", "10 mg", "15 mg", "25 mg", "50 mg", "100 mg", "1,000 mg", "25 mcg", "75 mcg", "0.125 mg")
COUNTS = (("1 tablet", "one tablet"), ("2 tablets", "two tablets"), ("1/2 tablet", "half a tablet"), ("1½ tablets", "1.5 tablets"), ("3 tablets", "3 tablets"), ("2 1/2 tablets", "2½ tablets"))
# As printed, and as a reader may write it. No two of them say the same.
OFTEN = (("daily", "once daily"), ("weekly", "once a week"), ("twice daily", "BID"), ("three times a day", "TID"), ("every other day", "every other day"), ("every 8 hours", "q8h"),
         ("in the morning", "in the morning"), ("at bedtime", "at night"), ("at 8:00 and 20:00", "at 8 am and 8 pm"), ("once monthly", "monthly"), ("as needed", "PRN"))
COLUMNS = ((("Morning", "in the morning"), ("Noon", "at noon"), ("Evening", "in the evening"), ("Bedtime", "at bedtime")),
           (("Morgens", "morgens"), ("Mittags", "mittags"), ("Abends", "abends"), ("Nachts", "nachts")),
           (("8:00", "8 am"), ("12:00", "at 12:00"), ("18:00", "6 pm"), ("22:00", "22:00")))
LAYOUTS = ("one line", "two on a line", "table", "time columns", "split lines", "sentences")


def _list(rng: random.Random, layout: str):
    """(printed lines, [{name, strength, count, often}]), each fact as (printed, read)."""
    n = rng.randint(2, 5) if layout != "two on a line" else rng.choice((2, 4))
    meds = [{"name": (name, name), "strength": (s := rng.choice(STRENGTHS), s.replace(",", "")), "count": rng.choice(COUNTS) if rng.random() < 0.6 else None, "often": rng.choice(OFTEN)}
            for name in rng.sample(NAMES, n)]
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
    how = [" ".join(m[k][0] for k in ("count", "often") if m[k]) for m in meds]
    if layout == "table":
        lines += [("Medication", "Strength", "How to take it")] + [(m["name"][0], m["strength"][0], h) for m, h in zip(meds, how)]
    elif layout == "split lines":
        lines += ["Current medications"]
        for m, h in zip(meds, how):
            lines += [f"{m['name'][0]} {m['strength'][0]}", f"Take {h}"]
    elif layout == "two on a line":
        parts = [f"{m['name'][0]} {m['strength'][0]} {h}" for m, h in zip(meds, how)]
        lines += ["Medications"] if rng.random() < 0.7 else []
        for a, b in zip(parts[::2], parts[1::2]):
            lines.append(rng.choice((f"{a}, {b}", f"{a} and {b}", f"{a} / {b}", f"{a}; {b}", f"{a} + {b}", (a, "", "", b))))
    elif layout == "sentences":
        lines += [f"{rng.choice(('He takes', 'She is on', 'Please continue'))} {m['name'][0]} {m['strength'][0]} {h}." for m, h in zip(meds, how)]
    else:
        lines += [rng.choice(("Medications", "Current medications:", "MEDICATION LIST"))] + [f"{m['name'][0]} {m['strength'][0]} {h}" for m, h in zip(meds, how)]
    return lines, meds


def _read(meds: list[dict]) -> list[dict]:
    out = []
    for m in meds:
        sig = ", ".join(f"{m['much']} {m['heads'][k][1]}" if m["much"] != "x" else m["heads"][k][1] for k in m["at"]) if "at" in m else " ".join(m[k][1] for k in ("count", "often") if m.get(k))
        out.append(_med(f"{m['name'][1]} {m['strength'][1]}", sig or None))
    return out


def _misread(rng: random.Random, meds: list[dict]) -> str | None:
    """Reads one fact of the list otherwise, or leaves it out. What was done, or None where that says the same."""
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
        m["often"] = rng.choice([o for o in OFTEN if o != m["often"]])
    elif done == "how often dropped":
        m["often"] = None
    elif done == "how often swapped":
        if m["often"] == other["often"]:
            return None
        m["often"], other["often"] = other["often"], m["often"]
    elif done == "count":
        if not m["count"]:
            return None
        m["count"] = rng.choice([c for c in COUNTS if c != m["count"]])
    elif not m["count"] or not other["count"] or m["count"] == other["count"]:
        return None
    else:
        m["count"], other["count"] = other["count"], m["count"]
    return done


def _run(layout: str, seeds: range) -> Counter:
    ran = Counter()
    for seed in seeds:
        rng = random.Random(f"{layout} {seed}")
        lines, meds = _list(rng, layout)
        assert _found(lines, _read(meds)) == ([], []), f"{layout} {seed}: read right"
        ran["read right"] += 1
        if done := _misread(rng, meds):
            assert _found(lines, _read(meds)) != ([], []), f"{layout} {seed}: {done}, and no mark on {lines} read as {_read(meds)}"
            ran["misread"] += 1
    return ran


@pytest.mark.parametrize("layout", LAYOUTS)
def test_a_list_read_right_gets_no_mark_and_one_wrong_fact_does(layout):
    ran = _run(layout, range(250))
    assert ran["read right"] == 250 and ran["misread"] > 150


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
