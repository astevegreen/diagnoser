"""The normal results a doctor's brief prints too (owner, 25 Dec 2026): partners of an abnormal result, and the values near a limit.

`RULES` holds the partners of each test and `NEAR` the two ranges, both exactly as the owner approved them: nothing here
says what a result means, and a pair or a range is added only when the owner approves it. `brief._labs` decides which
results are abnormal, and which way, from the lab's own flag and range.

- **Tests are matched by their LOINC code** on the row, never by a printed name. The codes and their meanings were looked up on
  the NLM Clinical Table Search Service, 25 Dec 2026. A row whose recorded specimen isn't the test's own matches nothing.
- **A glucose is a fasting one** by its code, or by a mark on its draw; the mark wins, as in `set_ranges`.
- **Which result:** the partner's from the same day as the abnormal one, else its newest (`extras`). Partners bring none of their own.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass

from diagnoser.normalize import specimen_key, unit_key


@dataclass(frozen=True)
class Test:
    label: str  # in the reason printed: "shown with TSH"
    codes: tuple[str, ...]
    urine: bool = False


TESTS: dict[str, Test] = {
    "tsh": Test("TSH", ("3016-3", "11580-8", "11579-0")),
    "free_t4": Test("free T4", ("3024-7", "14920-3", "83121-4", "83122-2")),
    "ferritin": Test("ferritin", ("2276-4", "20567-4", "14723-1", "24373-3")),
    "hemoglobin": Test("hemoglobin", ("718-7", "20509-6", "59260-0")),
    "mcv": Test("MCV", ("787-2", "30428-7")),
    "tsat": Test("transferrin saturation", ("2502-3", "14801-5")),
    "b12": Test("vitamin B12", ("2132-9", "14685-2")),
    "mma": Test("methylmalonic acid", ("13964-2", "2629-4")),
    "calcium": Test("calcium", ("17861-6", "2000-8", "49765-1")),  # total calcium: ionized calcium is another test
    "albumin": Test("albumin", ("1751-7", "61151-7", "61152-5", "54347-0")),
    "pth": Test("PTH", ("2731-8", "14866-8", "90741-0", "95768-8")),
    "magnesium": Test("magnesium", ("19123-9", "2601-3")),
    "potassium": Test("potassium", ("2823-3", "6298-4")),
    "creatinine": Test("creatinine", ("2160-0", "14682-9", "38483-4", "77140-2")),
    "egfr": Test("eGFR", ("98979-8", "62238-1", "33914-3", "48642-3", "48643-1", "98980-6", "69405-9", "77147-7", "50044-7", "70969-1",
                          "88293-6", "88294-4", "94677-2")),
    "acr": Test("urine albumin/creatinine ratio", ("9318-7", "14959-1", "32294-1", "30000-4", "14585-4", "77253-3", "89998-9",
                                                   "13705-9", "14958-3", "76401-9", "59159-4", "77254-1"), urine=True),
    "a1c": Test("A1c", ("4548-4", "17856-6", "4549-2", "17855-8", "59261-8")),
    "fasting_glucose": Test("fasting glucose", ("1558-6", "14771-0", "1557-8", "76629-5", "77145-1", "101476-0")),
    "alt": Test("ALT", ("1742-6", "1743-4", "1744-2")),
    "ast": Test("AST", ("1920-8", "30239-8", "88112-8")),
    "alp": Test("alkaline phosphatase", ("6768-6",)),
    "bilirubin": Test("bilirubin", ("1975-2", "14631-6", "42719-5", "77137-8")),  # total
    "ggt": Test("GGT", ("2324-2",)),
    "cholesterol": Test("total cholesterol", ("2093-3", "14647-2")),
    "hdl": Test("HDL", ("2085-9", "14646-4")),
    "ldl": Test("LDL", ("13457-7", "18262-6", "96259-7", "2089-1", "39469-2", "22748-8")),
    "triglycerides": Test("triglycerides", ("2571-8", "14927-8", "3043-7", "12951-0")),
    "vldl": Test("VLDL", ("13458-5", "2091-7", "25371-6")),
    "non_hdl": Test("non-HDL cholesterol", ("43396-1", "70204-3")),
    "cholesterol_hdl": Test("cholesterol/HDL ratio", ("9830-1", "32309-7")),
    "ldl_hdl": Test("LDL/HDL ratio", ("11054-4",)),
}
_LIPIDS = ("cholesterol", "hdl", "ldl", "triglycerides", "vldl", "non_hdl", "cholesterol_hdl", "ldl_hdl")
_GLUCOSE = frozenset({"2345-7", "2339-0", "14749-6"})  # says nothing of a fast: a fasting glucose only where its draw is marked so
_TEST = {code: key for key, t in TESTS.items() for code in t.codes}

LOW, HIGH, EITHER = "low", "high", None
# (the abnormal test, which way it is abnormal, its partners).
RULES: tuple[tuple[str, str | None, tuple[str, ...]], ...] = (
    ("tsh", EITHER, ("free_t4",)),
    ("ferritin", EITHER, ("hemoglobin", "mcv", "tsat")),
    ("hemoglobin", EITHER, ("ferritin", "mcv", "tsat")),
    ("b12", LOW, ("mma", "hemoglobin", "mcv")),
    ("calcium", EITHER, ("albumin", "pth")),
    ("calcium", LOW, ("magnesium",)),
    ("potassium", LOW, ("magnesium",)),
    ("creatinine", EITHER, ("acr",)),
    ("egfr", EITHER, ("acr",)),
    ("a1c", EITHER, ("fasting_glucose",)),
    ("fasting_glucose", EITHER, ("a1c",)),
    ("alt", EITHER, ("alp", "bilirubin", "albumin")),
    ("ast", EITHER, ("alp", "bilirubin", "albumin")),
    ("alp", HIGH, ("ggt",)),
    *((test, EITHER, tuple(t for t in _LIPIDS if t != test)) for test in _LIPIDS),
)
# test -> (from, to, both included; the units, as `unit_key` spells them, it holds for: no other unit is converted).
NEAR: dict[str, tuple[float, float, frozenset[str]]] = {
    "b12": (200, 350, frozenset({"pg/ml", "ng/l"})),
    "a1c": (5.7, 6.4, frozenset({"%", "%oftotalhgb", "%oftotalhb"})),
}
NEAR_SAID = "near a limit"
_IFCC = "59261-8"  # an A1c on the other scale, so the range above isn't its own whatever unit is printed

_BLOOD_WORDS = frozenset({"blood", "serum", "plasma", "ser", "plas"})
_OTHER_WORDS = frozenset({"urine", "fluid", "cord", "stool", "semen", "saliva", "spot"})


def _own_specimen(specimen: str | None, urine: bool) -> bool:
    said = specimen_key(specimen)
    words = set(said.split())
    if not said:
        return True  # the code says it
    return "urine" in words if urine else bool(words & _BLOOD_WORDS) and not words & _OTHER_WORDS


def test_of(r: dict) -> str | None:
    """Which of `TESTS` a result row is, or None."""
    key = _TEST.get(r["loinc"] or "")
    if key == "fasting_glucose" or r["loinc"] in _GLUCOSE:
        marked = r["fasting"] if r["fasting"] in (0, 1) else None
        key = "fasting_glucose" if marked == 1 or (key and marked is None) else None
    return key if key and _own_specimen(r["specimen"], TESTS[key].urine) else None


@dataclass
class Extra:
    row: dict
    after: int | None  # the id of the abnormal result it prints after; None for one that stands on its own
    reason: str


def extras(rows: Sequence[dict], abnormal: Sequence[tuple[dict, str | None]], listed: Collection[int]) -> list[Extra]:
    """The results to print beside the `abnormal` ones, each given with the way it is ("low", "high", or None when the lab
    doesn't say). `rows` are the results that may print, oldest first; `listed` holds the ids of those that print anyway.
    The ones near a limit come first: when only some fit, those stay. No older result of a test prints beside a newer one: the
    partner is then the newer one, once."""
    found: dict[str, list[dict]] = {}
    for r in rows:
        if key := test_of(r):
            found.setdefault(key, []).append(r)
    near = []
    for key, (low, high, units) in NEAR.items():
        r = found.get(key, [None])[-1]
        if (r is not None and r["id"] not in listed and r["loinc"] != _IFCC and not r["comparator"] and r["value_num"] is not None
                and low <= r["value_num"] <= high and unit_key(r["unit_raw"]) in units):
            near.append(r)
    chosen: list[tuple[dict, dict, str, str]] = []  # (the abnormal result, its partner, their tests)
    for a, way in abnormal:
        own = test_of(a)
        for test, needed, partners in RULES:
            if test != own or needed not in (None, way):
                continue
            for partner in partners:
                rs = found.get(partner)
                if not rs:
                    continue
                r = next((r for r in reversed(rs) if a["day"] and r["day"] == a["day"]), rs[-1])
                chosen.append((a, r, own, partner))
    printed = {*listed, *(r["id"] for r in near), *(r["id"] for _a, r, _own, _partner in chosen)}
    picked: dict[int, tuple[dict, int, list[str]]] = {}
    for a, _r, own, partner in chosen:
        r = next(r for r in reversed(found[partner]) if r["id"] in printed)  # the newest one on the brief
        if r["id"] in listed:
            continue
        labels = picked.setdefault(r["id"], (r, a["id"], []))[2]
        if TESTS[own].label not in labels:
            labels.append(TESTS[own].label)
    beside = {i: f"shown with {', '.join(labels)}" for i, (_r, _after, labels) in picked.items()}
    out = [Extra(r, picked[r["id"]][1] if r["id"] in picked else None, "; ".join(x for x in (beside.get(r["id"]), NEAR_SAID) if x)) for r in near]
    taken = {e.row["id"] for e in out}
    return out + [Extra(r, after, beside[i]) for i, (r, after, _labels) in picked.items() if i not in taken]
