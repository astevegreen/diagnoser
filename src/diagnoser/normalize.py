"""Lab normalization in `rebuild` (PLAN §5.1 `lab_results`, §6 M1 Normalization).

Three passes over the cache's `lab_results`, after the verified records and the
events are loaded. Files stay the source of truth; nothing here writes them.

1. **LOINC:** a row without a code takes one from `mappings/loinc_map.json`,
   the owner-confirmed map, keyed by the test name as printed, normalized by
   `analyte_key` ("Hemoglobin A1c" -> "hemoglobin a1c"). A key may add the
   specimen, `glucose|urine` (`map_key`): that entry wins for the name's rows with
   that specimen, and the bare name covers the rest, rows with no recorded
   specimen among them. `glucose|(none)` (`blank_key`) is only for rows with no
   recorded specimen, and wins over the bare name there. It never reaches a row
   that records one, nor one from a report that shows a test on urine or another
   sample, or has rows still held for review (`lab_names.other_samples`). Specimen spellings are matched by the `SPECIMENS` list.
   Code that doesn't know a kind of key refuses the whole file instead of misreading
   it (a name with a specimen: before 21 Dec 2026; `(none)`: before 25 Dec 2026),
   so update both machines before saving one. A code already on the
   row (FHIR carries its own) is kept. The owner confirms map entries on the
   page; agents only propose (PLAN §4.5). `dump_map` is the one writer's format.
2. **Units:** a row with a code and a number gets `value_std` and `unit_std`
   from the unit table: one standard unit per code and a factor for each unit
   it is printed in. The same factor converts the reference bounds. A unit the
   table doesn't know leaves the standard columns empty, for review. The
   comparator is never touched: `<0.5` stays `<`.
3. **De-duplication:** two rows are the same result when their profile, code,
   collection day and comparator match and `value_std` is equal within the
   rounding of the less precise one (a FHIR value has none: JSON may write 2.0
   as 2, so its digits don't say). The canonical copy is the vendor's lab
   report, then FHIR, then a summary (a visit note, a letter); the others get
   `duplicate_of`. The owner's `dedup_override` events, made on the page, win:
   `separate` keeps two rows apart, `same` joins them with `a` canonical
   while both have the same LOINC code.
   Rows are named in events by document and row key (rowkey.py), because
   cache ids change on every rebuild; older events name them by position.

Output is counts only.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from collections.abc import Iterable
from decimal import Decimal
from pathlib import Path

from diagnoser import rowkey
from diagnoser.errors import UserError

MAP_PATH = ("mappings", "loinc_map.json")
COUNTS = ("loinc_mapped", "loinc_auto", "units_standard", "units_unknown", "duplicates")
_LOINC = re.compile(r"\d{1,7}-\d")


# ---- the LOINC map -----------------------------------------------------------------


def analyte_key(name: str | None) -> str:
    """A test name as the map keys it: case-folded, punctuation as spaces, spaces collapsed."""
    return " ".join(re.sub(r"[^\w%]+", " ", (name or "").casefold()).split())


# How a specimen is printed -> how the map keys it. Serum and plasma are one: the unit table's chemistry codes are
# LOINC "Ser/Plas" codes, which cover both. Blood is apart (LOINC has whole-blood codes of its own, as for the CBC), and
# so is a 24-hour urine. A spelling that isn't here is kept as written, so it only ever matches itself.
SPECIMENS: dict[str, tuple[str, ...]] = {
    "serum or plasma": ("serum", "plasma", "ser", "plas", "ser plas", "serum plasma", "plasma serum", "plasma or serum",
                        "blood serum", "blood plasma"),
    "blood": ("whole blood", "bld", "wb"),
    "urine": ("ur", "random urine", "urine random", "spot urine", "urine spot"),
    "24 hour urine": ("24 hr urine", "24 h urine", "24hr urine", "24h urine", "urine 24 hour", "urine 24 hr", "urine 24 h",
                      "urine 24hr", "urine 24h"),
    "cerebrospinal fluid": ("csf", "cerebral spinal fluid"),
    "stool": ("feces", "faeces"),
    # Seminal plasma and washed semen are other LOINC tests, so they aren't listed.
    "semen": ("ejaculate", "seminal fluid", "semen ejaculate", "sem", "smn"),
}
_SPECIMEN = {spelling: name for name, others in SPECIMENS.items() for spelling in (name, *others)}


def specimen_key(specimen: str | None) -> str:
    """A specimen as the map keys it: its name in `SPECIMENS`, else as written (as `analyte_key` folds it); "" for none.

    The words "specimen" and "sample" don't count when looking it up ("Serum specimen")."""
    folded = analyte_key(specimen)
    return _SPECIMEN.get(" ".join(w for w in folded.split() if w not in ("specimen", "sample")), folded)


def map_key(name: str | None, specimen: str | None = None) -> str:
    """The map's key for a test name, or for the name with a specimen: `glucose|urine`. `analyte_key` leaves no `|` in a name."""
    sp = specimen_key(specimen)
    return f"{analyte_key(name)}|{sp}" if sp else analyte_key(name)


# The specimen part of a key for rows that record none. The brackets keep it apart from any printed specimen, "None" included
# (`analyte_key` leaves none), and make code that doesn't know it refuse the file.
NO_SPECIMEN = "(none)"


def blank_key(name: str | None) -> str:
    """The map's key for a test name's rows with no recorded specimen: `glucose|(none)`."""
    return f"{analyte_key(name)}|{NO_SPECIMEN}"


def map_entry(entries: dict[str, str], name: str | None, specimen: str | None, *, blank_ok: bool = False) -> str | None:
    """The key of the entry that gives a row its code: the name with its specimen, else the name alone, else None.

    A row with no recorded specimen takes the name's `(none)` entry first, but only with `blank_ok`: the caller has checked
    that nothing shows it to be of another sample (`lab_names.blank_ok`).

    An entry whose specimen is as the row prints it counts too, so one saved before `SPECIMENS` learned a spelling keeps working."""
    bare = analyte_key(name)
    if specimen_key(specimen):
        keys = (map_key(name, specimen), f"{bare}|{analyte_key(specimen)}", bare)
    else:
        keys = (blank_key(name), bare) if blank_ok else (bare,)
    return next((k for k in keys if k in entries), None)


def _folded(key: str) -> str:
    name, *rest = key.split("|")
    return "|".join((analyte_key(name), *(part if part == NO_SPECIMEN else analyte_key(part) for part in rest)))


def _key_ok(key: str) -> bool:
    parts = key.split("|")
    return len(parts) <= 2 and all(parts) and key == _folded(key)


def loinc_ok(code: str) -> bool:
    """A LOINC code with a correct mod-10 check digit, as `4548-4`."""
    if not isinstance(code, str) or not _LOINC.fullmatch(code):
        return False
    body, check = code.split("-")
    digits = [int(d) for d in body]
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 0:  # from the right: double every other digit, starting with the last
            d *= 2
            d = d // 10 + d % 10
        total += d
    return (10 - total % 10) % 10 == int(check)


def read_map(text: str) -> dict[str, str]:
    """The map's entries, refusing the whole file when a key isn't a test name, `name|specimen` or `name|(none)`, or a value isn't a LOINC code. Errors name no entries."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise UserError("mappings/loinc_map.json isn't JSON") from None
    if not isinstance(data, dict):
        raise UserError("mappings/loinc_map.json isn't an object of test name to LOINC code")
    out: dict[str, str] = {}
    for n, (name, code) in enumerate(sorted(data.items()), 1):
        if not isinstance(code, str) or not loinc_ok(code):
            raise UserError(f"mappings/loinc_map.json entry {n} isn't a valid LOINC code")
        if not _key_ok(name):
            raise UserError(f"mappings/loinc_map.json entry {n} isn't keyed by the normalized test name, by name|specimen or by name|(none). "
                            "If a newer Diagnoser saved the file, update this one")
        out[name] = code
    return out


def dump_map(entries: dict[str, str]) -> str:
    """The map file's canonical text: `read_map(dump_map(m)) == m`, and dumping it again changes nothing."""
    clean = {_folded(k): v for k, v in entries.items()}
    if len(clean) != len(entries):
        raise UserError("two test names in the map are one name once case and punctuation are set aside")
    read_map(json.dumps(clean))  # refuse what read_map would
    return json.dumps(dict(sorted(clean.items())), indent=2, ensure_ascii=False) + "\n"


def load_map(root: Path) -> dict[str, str]:
    path = root.joinpath(*MAP_PATH)
    try:
        return read_map(path.read_text(encoding="utf-8")) if path.exists() else {}
    except UnicodeDecodeError:
        raise UserError("mappings/loinc_map.json isn't saved as UTF-8") from None


def auto_undone(root: Path) -> set[tuple[str, str]]:
    """(map key, loinc) pairs the owner undid with 'Not this test' (`loinc_auto_undone` events)."""
    from diagnoser import events

    out: set[tuple[str, str]] = set()
    for _profile, ev in events.read(root, ("loinc_auto_undone",)):
        key, code = ev.get("key"), ev.get("loinc")
        if isinstance(key, str) and isinstance(code, str) and key and loinc_ok(code):
            out.add((key, code))
    return out


def _digest(entries: dict[str, str], undone: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset()) -> str:
    payload = dump_map(entries)
    if undone:
        payload += "\n" + json.dumps(sorted(undone), separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def map_behind(conn: sqlite3.Connection, entries: dict[str, str], undone: set[tuple[str, str]] | frozenset[tuple[str, str]] = frozenset()) -> bool:
    """Whether the cache was built with another map or undo set than this one."""
    row = conn.execute("SELECT value FROM meta WHERE key = 'loinc_map'").fetchone()
    return row[0] != _digest(entries, undone) if row else (any("|" in k for k in entries) or bool(undone))


# ---- the unit table ---------------------------------------------------------------
# One standard unit per LOINC code, and the factor from each unit it is printed in
# (value_std = value * factor), keyed by `unit_key`. Unit conversions only: no
# reference ranges, no flags.
#
# Codes: the serum/plasma (or whole-blood, for the CBC) code US labs report, checked
# against the LOINC table (NLM Clinical Tables LOINC search, Dec 2026). As for LDL, one
# entry per mass code: a result printed in molar units converts into it, rather than a
# second entry for the separate molar code.
# Standard unit: the conventional US unit. Factors: from molar mass (IUPAC atomic
# weights), the molar mass named beside each entry; they agree with the published
# SI conversion table (Young DS, "Implementation of SI units for clinical laboratory
# data", Ann Intern Med 1987;106:114-129, as reprinted in the AMA Manual of Style),
# which tests/test_normalize.py checks entry by entry.

_PER_UL_THOUSANDS = {  # 10^3/uL = 10^9/L; cells/uL is a thousandth of it
    **dict.fromkeys(("10^3/ul", "k/ul", "thou/ul", "thousand/ul", "10^9/l", "giga/l"), 1.0),
    **dict.fromkeys(("/ul", "cells/ul"), 0.001),
}
_PER_UL_MILLIONS = dict.fromkeys(("10^6/ul", "m/ul", "mil/ul", "million/ul", "10^12/l", "tera/l"), 1.0)  # 10^6/uL = 10^12/L
_PERCENT = {"%": 1.0}
_G_DL = {"g/dl": 1.0, "g/l": 0.1}
_ENZYME = {"u/l": 1.0, "iu/l": 1.0, "ukat/l": 60.0}  # 1 ukat = 1 umol/s = 60 umol/min = 60 U
_MMOL_L = {"mmol/l": 1.0, "meq/l": 1.0}  # monovalent ions: 1 mEq = 1 mmol
_GLUCOSE = {"mg/dl": 1.0, "mmol/l": 18.016}  # glucose 180.16 g/mol (Young: x 0.05551)
_CHOLESTEROL = {"mg/dl": 1.0, "mmol/l": 38.67}  # cholesterol 386.65 g/mol (Young: mg/dL x 0.02586 = mmol/L)
_EGFR = dict.fromkeys(("ml/min/1.73", "ml/min/1.73m2", "ml/min/1.73m^2", "ml/min/1.73m²", "ml/min/{1.73_m2}", "ml/min/1.73sqm"), 1.0)
_ESR = {"mm/h": 1.0, "mm/hr": 1.0}
# Semen counts, in millions. `unit_key` folds case, so "M/mL" is `m/ml`: for a count of cells it can only be million (milli
# means nothing there), and only the semen codes take it. Left out as unclear: "mil" (also a thousand), "MM" and a bare "M".
_TEN6 = ("10^6", "million", "millions", "mill", "mio")
_PER_ML_MILLIONS = {  # 10^6/mL = 10^3/uL = 10^9/L
    **_PER_UL_THOUSANDS,
    **{f"{n}/ml": 1.0 for n in (*_TEN6, "m", "millionsperm")}, "millionperml": 1.0,
    **dict.fromkeys(("/ml", "cells/ml", "sperm/ml"), 1e-6),
}
_MILLIONS = {  # a number in the whole ejaculate, never per volume
    **dict.fromkeys((*_TEN6, "millionsperm"), 1.0),
    **{f"{n}/{per}": 1.0 for n in (*_TEN6, "m") for per in ("ejaculate", "ejac")}, "millionperejaculate": 1.0,
    **dict.fromkeys(("/ejaculate", "sperm/ejaculate"), 1e-6),
}

_PH = {"ph": 1.0, "[ph]": 1.0, "phunits": 1.0, "": 1.0}  # mostly printed with no unit
_RATIO = {"": 1.0, "ratio": 1.0, "{ratio}": 1.0}
_SECONDS = dict.fromkeys(("s", "sec", "sec.", "secs", "second", "seconds"), 1.0)
_NG_ML = {"ng/ml": 1.0, "ug/l": 1.0}
_GONADOTROPIN = dict.fromkeys(("miu/ml", "mu/ml", "iu/l", "u/l"), 1.0)  # here U is the international unit, not an enzyme's
_BILIRUBIN = {"mg/dl": 1.0, "umol/l": 0.058466}  # 584.66 g/mol (Young: x 17.10)
_APO = {"mg/dl": 1.0, "g/l": 100.0, "mg/l": 0.1}
_URINE_ALBUMIN = {"mg/l": 1.0, "ug/ml": 1.0, "mg/dl": 10.0}
_CREAT = ("", "creat", "creat.", "{creat}", "crea", "creatinine", "cr", "ofcreatinine")  # "mg/g creat"
_PER_CREATININE = {  # creatinine 113.12 g/mol, so 1 mg/mmol is 8.840 mg/g
    **{f"{u}{c}": f for u, f in (("mg/g", 1.0), ("ug/mg", 1.0), ("mg/mg", 1000.0), ("g/g", 1000.0), ("mg/mmol", 8.8402), ("g/mol", 8.8402)) for c in _CREAT},
}
_PER_DAY = ("/24h", "/24hr", "/24hrs", "/24hour", "/24hours", "/day", "/d")
_IU_ML = {"iu/ml": 1.0, "kiu/l": 1.0}  # never a bare U/mL: there U is the assay's own unit, not the international one
_PG_ML = {"pg/ml": 1.0, "ng/l": 1.0}
_UG_ML = {"ug/ml": 1.0, "mg/l": 1.0}
_ASSAY_U_ML = {"u/ml": 1.0}  # U is the assay's own unit; never IU/mL
_ALLERGEN = {"ku/l": 1.0, "kua/l": 1.0, "kiu/l": 1.0}  # LOINC's unit is k[IU]/L, and labs print kU/L. For IgE only (`checks._FACTORS`)
_STOOL_MASS = {**dict.fromkeys(("ug/g", "mg/kg", "ug/gstool", "ug/g{stool}"), 1.0)}


def _ddimer(kind: str) -> dict[str, float]:
    """Mass units that say the kind. A plain one is left for review under either code: FEU and DDU differ about twofold,
    and a plain unit in both entries would also make the two one unit to `checks.same_unit`."""
    sizes = (("ng", "ml", 1.0), ("ug", "l", 1.0), ("ug", "ml", 1000.0), ("mg", "l", 1000.0))
    return {unit: f for m, v, f in sizes for unit in (f"{m}/{v}{kind}", f"{m}/{v}{{{kind}}}", f"{m}/{v}({kind})", f"{m}{kind}/{v}")}


UNITS: dict[str, tuple[str, dict[str, float]]] = {
    # The fixtures' four.
    "4548-4": ("%", {**_PERCENT, "%oftotalhgb": 1.0, "%oftotalhb": 1.0}),  # hemoglobin A1c (NGSP); mmol/mol is affine, not a factor
    "13457-7": ("mg/dL", _CHOLESTEROL),  # LDL cholesterol, calculated
    "3016-3": ("mIU/L", {"miu/l": 1.0, "uiu/ml": 1.0, "mu/l": 1.0}),  # TSH
    "1988-5": ("mg/L", {"mg/l": 1.0, "mg/dl": 10.0}),  # C reactive protein
    # CBC (whole blood, automated count).
    "6690-2": ("10^3/uL", _PER_UL_THOUSANDS),  # WBC
    "789-8": ("10^6/uL", _PER_UL_MILLIONS),  # RBC
    "718-7": ("g/dL", {**_G_DL, "mmol/l": 1.6114}),  # hemoglobin; per Hb monomer, 16114.5 g/mol (Young: g/dL x 0.6206 = mmol/L)
    "4544-3": ("%", {"%": 1.0, "l/l": 100.0}),  # hematocrit
    "787-2": ("fL", {"fl": 1.0, "um3": 1.0}),  # MCV
    "785-6": ("pg", {"pg": 1.0, "fmol": 16.1145}),  # MCH; per Hb monomer, 16114.5 g/mol
    "786-4": ("g/dL", {**_G_DL, "mmol/l": 1.6114}),  # MCHC; per Hb monomer
    "788-0": ("%", _PERCENT),  # RDW (CV); RDW-SD in fL has no current code of its own and stays for review
    "777-3": ("10^3/uL", _PER_UL_THOUSANDS),  # platelets
    "751-8": ("10^3/uL", _PER_UL_THOUSANDS),  # neutrophils, absolute
    "731-0": ("10^3/uL", _PER_UL_THOUSANDS),  # lymphocytes, absolute
    "742-7": ("10^3/uL", _PER_UL_THOUSANDS),  # monocytes, absolute
    "711-2": ("10^3/uL", _PER_UL_THOUSANDS),  # eosinophils, absolute
    "704-7": ("10^3/uL", _PER_UL_THOUSANDS),  # basophils, absolute
    "770-8": ("%", _PERCENT),  # neutrophils, % of leukocytes
    "736-9": ("%", _PERCENT),  # lymphocytes, %
    "5905-5": ("%", _PERCENT),  # monocytes, %
    "713-8": ("%", _PERCENT),  # eosinophils, %
    "706-2": ("%", _PERCENT),  # basophils, %
    # CMP.
    "2345-7": ("mg/dL", _GLUCOSE),  # glucose
    "1558-6": ("mg/dL", _GLUCOSE),  # fasting glucose
    "3094-0": ("mg/dL", {"mg/dl": 1.0, "mmol/l": 2.8014}),  # urea nitrogen; mmol/L of urea carries 2 N, 28.014 g/mol (Young: x 0.357)
    "2160-0": ("mg/dL", {"mg/dl": 1.0, "umol/l": 0.011312, "mmol/l": 11.312}),  # creatinine, 113.12 g/mol (Young: x 88.4)
    "98979-8": ("mL/min/1.73m2", _EGFR),  # eGFR, CKD-EPI 2021
    "62238-1": ("mL/min/1.73m2", _EGFR),  # eGFR, CKD-EPI 2009
    "33914-3": ("mL/min/1.73m2", _EGFR),  # eGFR, MDRD
    "48642-3": ("mL/min/1.73m2", _EGFR),  # eGFR, MDRD, older race-split code
    "48643-1": ("mL/min/1.73m2", _EGFR),  # eGFR, MDRD, older race-split code
    "2951-2": ("mmol/L", _MMOL_L),  # sodium
    "2823-3": ("mmol/L", _MMOL_L),  # potassium
    "2075-0": ("mmol/L", _MMOL_L),  # chloride
    "2028-9": ("mmol/L", _MMOL_L),  # carbon dioxide, total
    "1963-8": ("mmol/L", _MMOL_L),  # bicarbonate
    "17861-6": ("mg/dL", {"mg/dl": 1.0, "mmol/l": 4.0078}),  # calcium, 40.078 g/mol (Young: x 0.2495)
    "2885-2": ("g/dL", _G_DL),  # total protein
    "1751-7": ("g/dL", _G_DL),  # albumin
    "10834-0": ("g/dL", _G_DL),  # globulin, calculated
    "1759-0": ("ratio", _RATIO),  # albumin/globulin, a mass ratio with no unit
    "1975-2": ("mg/dL", _BILIRUBIN),  # bilirubin, total
    "6768-6": ("U/L", _ENZYME),  # alkaline phosphatase
    "1920-8": ("U/L", _ENZYME),  # AST
    "1742-6": ("U/L", _ENZYME),  # ALT
    # Lipid panel (LDL above).
    "2093-3": ("mg/dL", _CHOLESTEROL),  # cholesterol, total
    "2085-9": ("mg/dL", _CHOLESTEROL),  # HDL cholesterol
    "43396-1": ("mg/dL", _CHOLESTEROL),  # non-HDL cholesterol
    "13458-5": ("mg/dL", _CHOLESTEROL),  # VLDL cholesterol, calculated
    "18262-6": ("mg/dL", _CHOLESTEROL),  # LDL cholesterol, direct assay
    "2571-8": ("mg/dL", {"mg/dl": 1.0, "mmol/l": 88.57}),  # triglycerides, as triolein 885.4 g/mol (Young: x 0.01129)
    # Thyroid. T4 776.87 g/mol, T3 650.98 g/mol.
    "3024-7": ("ng/dL", {"ng/dl": 1.0, "ng/l": 0.1, "pg/ml": 0.1, "pmol/l": 0.077687}),  # free T4 (Young: x 12.87)
    "3051-0": ("pg/mL", {"pg/ml": 1.0, "ng/l": 1.0, "pmol/l": 0.65098}),  # free T3 (Young: x 1.536)
    "3026-2": ("ug/dL", {"ug/dl": 1.0, "ug/l": 0.1, "nmol/l": 0.077687}),  # T4, total (Young: x 12.87)
    "3053-6": ("ng/dL", {"ng/dl": 1.0, "ng/ml": 100.0, "nmol/l": 65.098}),  # T3, total (Young: x 0.01536)
    # Iron studies. Iron 55.845 g/mol.
    "2498-4": ("ug/dL", {"ug/dl": 1.0, "umol/l": 5.5845}),  # iron (Young: x 0.1791)
    "2500-7": ("ug/dL", {"ug/dl": 1.0, "umol/l": 5.5845}),  # iron binding capacity, total (TIBC)
    "2276-4": ("ng/mL", {"ng/ml": 1.0, "ug/l": 1.0}),  # ferritin; pmol/L is rare and left out
    "2502-3": ("%", _PERCENT),  # iron saturation (transferrin saturation)
    # Vitamins.
    "62292-8": ("ng/mL", {"ng/ml": 1.0, "ug/l": 1.0, "nmol/l": 0.40064}),  # 25-OH vitamin D2+D3, as D3 400.64 g/mol (x 2.496)
    "1989-3": ("ng/mL", {"ng/ml": 1.0, "ug/l": 1.0, "nmol/l": 0.40064}),  # 25-OH vitamin D3, 400.64 g/mol
    "2132-9": ("pg/mL", {"pg/ml": 1.0, "ng/l": 1.0, "pmol/l": 1.3554}),  # vitamin B12, cyanocobalamin 1355.4 g/mol (Young: x 0.7378)
    "2284-8": ("ng/mL", {"ng/ml": 1.0, "ug/l": 1.0, "nmol/l": 0.44140}),  # folate, folic acid 441.40 g/mol (Young: x 2.266)
    # Other chemistry.
    "19123-9": ("mg/dL", {"mg/dl": 1.0, "mmol/l": 2.4305, "meq/l": 1.21525}),  # magnesium, 24.305 g/mol, divalent (Young: x 0.4114)
    "2777-1": ("mg/dL", {"mg/dl": 1.0, "mmol/l": 3.0974}),  # phosphate, as phosphorus 30.974 g/mol (Young: x 0.3229)
    "3084-1": ("mg/dL", {"mg/dl": 1.0, "umol/l": 0.016811, "mmol/l": 16.811}),  # urate, 168.11 g/mol (Young: x 59.48)
    # Insulin: pmol/L is left out; the factor to uIU/mL is 6.00 or 6.945 by convention, and a guess would bend the trend.
    "20448-7": ("uIU/mL", {"uiu/ml": 1.0, "miu/l": 1.0, "mu/l": 1.0}),
    "30522-7": ("mg/L", {"mg/l": 1.0, "mg/dl": 10.0}),  # C reactive protein, high sensitivity: its own series, apart from 1988-5
    "30341-2": ("mm/h", _ESR),  # ESR
    "4537-7": ("mm/h", _ESR),  # ESR, Westergren
    # Semen analysis (`semen.py` has LOINC's names). Checked 23 Dec 2026. Deprecated and not used: 10586-6 (volume), 10595-7
    # (concentration), 13628-3 (motility). A code for washed, concentrated, post-vasectomy or timed semen is another test.
    "3160-9": ("mL", {"ml": 1.0, "cc": 1.0}),  # volume
    "9780-8": ("10^6/mL", _PER_ML_MILLIONS),  # sperm concentration
    "107184-4": ("10^6", _MILLIONS),  # total sperm count
    "6800-7": ("%", _PERCENT),  # motile sperm, total motility
    "14194-5": ("%", _PERCENT),  # progressive motility
    "10620-3": ("%", _PERCENT),  # non-progressive motility
    "10611-2": ("%", _PERCENT),  # immotile
    "10622-9": ("%", _PERCENT),  # normal forms; LOINC has no code by criteria (strict or other)
    "10613-8": ("%", _PERCENT),  # vitality
    "2752-4": ("pH", _PH),  # pH
    "10580-9": ("min", {**dict.fromkeys(("min", "mins", "minute", "minutes"), 1.0), **dict.fromkeys(("h", "hr", "hour", "hours"), 60.0)}),  # liquefaction time
    "10579-1": ("10^6/mL", _PER_ML_MILLIONS),  # leukocytes; a count per high power field is another code
    "10585-8": ("10^6/mL", _PER_ML_MILLIONS),  # round cells
    "104620-0": ("%", _PERCENT),  # DNA fragmentation index, by flow cytometry
    "107482-2": ("10^6", _MILLIONS),  # total motile sperm count
    # Hormones (`lab_names.py` has LOINC's names for these and the entries below). Checked 23 Dec 2026. Left out: prolactin in
    # mIU/L and AMH in pmol/L, whose factors are the assay's convention, not a molar mass.
    "2986-8": ("ng/dL", {"ng/dl": 1.0, "ng/ml": 100.0, "ug/l": 100.0, "nmol/l": 28.842}),  # testosterone, 288.42 g/mol (Young: x 0.03467)
    "2991-8": ("pg/mL", {"pg/ml": 1.0, "ng/l": 1.0, "ng/dl": 10.0, "pmol/l": 0.28842, "nmol/l": 288.42}),  # free testosterone
    "2990-0": ("ng/dL", {"ng/dl": 1.0, "ng/ml": 100.0, "nmol/l": 28.842}),  # bioavailable testosterone
    "13967-5": ("nmol/L", {"nmol/l": 1.0}),  # SHBG
    "2243-4": ("pg/mL", {"pg/ml": 1.0, "ng/l": 1.0, "ng/dl": 10.0, "pmol/l": 0.27238}),  # estradiol, 272.38 g/mol (Young: x 3.671)
    "2839-9": ("ng/mL", {**_NG_ML, "ng/dl": 0.01, "nmol/l": 0.31446}),  # progesterone, 314.46 g/mol (Young: x 3.180)
    "15067-2": ("mIU/mL", _GONADOTROPIN),  # FSH
    "10501-5": ("mIU/mL", _GONADOTROPIN),  # LH
    "2842-3": ("ng/mL", _NG_ML),  # prolactin
    "38476-8": ("ng/mL", _NG_ML),  # anti-Mullerian hormone
    "2143-6": ("ug/dL", {"ug/dl": 1.0, "ug/l": 0.1, "ng/ml": 0.1, "nmol/l": 0.036246}),  # cortisol, 362.46 g/mol (Young: x 27.59)
    "2191-5": ("ug/dL", {"ug/dl": 1.0, "ug/l": 0.1, "ng/ml": 0.1, "umol/l": 36.849}),  # DHEA sulfate, 368.49 g/mol
    "1668-3": ("ng/dL", {"ng/dl": 1.0, "ng/ml": 100.0, "ug/l": 100.0, "nmol/l": 33.046}),  # 17-hydroxyprogesterone, 330.46 g/mol
    "2731-8": ("pg/mL", {"pg/ml": 1.0, "ng/l": 1.0, "pmol/l": 9.4247}),  # intact PTH, 9424.7 g/mol
    # Heart risk. Lipoprotein(a) has a mass and a molar code: its particles differ in size, so no factor joins them.
    "1884-6": ("mg/dL", _APO),  # apolipoprotein B
    "1869-7": ("mg/dL", _APO),  # apolipoprotein A-I
    "10835-7": ("mg/dL", _APO),  # lipoprotein(a), mass
    "43583-4": ("nmol/L", {"nmol/l": 1.0}),  # lipoprotein(a), molar
    "13965-9": ("umol/L", {"umol/l": 1.0}),  # homocysteine
    # Heart muscle and strain. Checked 23 Dec 2026, as the two groups below. A high-sensitivity troponin is another assay, so
    # its codes and the conventional ones share no chart. A conventional one takes no ng/L: such a result is usually a
    # high-sensitivity one whose name doesn't say so. BNP and NT-proBNP in pmol/L are left out: LOINC has codes of their own.
    "10839-9": ("ng/mL", _NG_ML),  # troponin I, conventional
    "6598-7": ("ng/mL", _NG_ML),  # troponin T, conventional
    "89579-7": ("ng/L", {**_PG_ML, "ng/ml": 1000.0, "ug/l": 1000.0}),  # troponin I, high-sensitivity
    "67151-1": ("ng/L", {**_PG_ML, "ng/ml": 1000.0, "ug/l": 1000.0}),  # troponin T, high-sensitivity
    "30934-4": ("pg/mL", _PG_ML),  # BNP
    "33762-6": ("pg/mL", _PG_ML),  # NT-proBNP
    # Thyroid antibodies.
    "8099-4": ("IU/mL", _IU_ML),  # thyroid peroxidase (TPO) antibody
    "8098-6": ("IU/mL", _IU_ML),  # thyroglobulin antibody
    "5385-0": ("IU/L", {"iu/l": 1.0, "miu/ml": 1.0}),  # TSH receptor antibody (TRAb)
    "30166-3": ("%", {**_PERCENT, "%baseline": 1.0, "%ofbaseline": 1.0}),  # TSI, percent of baseline
    # Other antibodies. A titer is a dilution: "1:80" is no number, and stays as printed.
    "29953-7": ("titer", {"titer": 1.0, "{titer}": 1.0, "": 1.0}),  # ANA titer
    "11572-5": ("IU/mL", _IU_ML),  # rheumatoid factor
    "53027-9": ("U/mL", {"u/ml": 1.0}),  # anti-CCP; U is the assay's own unit, as LOINC has it
    "33935-8": ("U/mL", {"u/ml": 1.0}),  # anti-CCP IgG
    "5130-0": ("IU/mL", _IU_ML),  # anti-dsDNA
    "33800-4": ("IU/mL", _IU_ML),  # anti-dsDNA IgG
    "31017-7": ("U/mL", {"u/ml": 1.0}),  # tissue transglutaminase IgA
    "19113-0": ("IU/mL", {**_IU_ML, "ku/l": 1.0}),  # total IgE; labs print the international unit as kU/L too
    # Kidney and urine. A strip's words ("negative") and a count per high power field have no number to chart.
    "33863-2": ("mg/L", {"mg/l": 1.0, "mg/dl": 10.0}),  # cystatin C
    "3097-3": ("ratio", _RATIO),  # urea nitrogen/creatinine, a mass ratio
    "9318-7": ("mg/g", _PER_CREATININE),  # albumin/creatinine
    "14959-1": ("mg/g", _PER_CREATININE),  # microalbumin/creatinine
    "1754-1": ("mg/L", _URINE_ALBUMIN),  # albumin
    "14957-5": ("mg/L", _URINE_ALBUMIN),  # microalbumin
    "2161-8": ("mg/dL", {"mg/dl": 1.0, "g/l": 100.0, "umol/l": 0.011312, "mmol/l": 11.312}),  # creatinine, 113.12 g/mol
    "2888-6": ("mg/dL", {"mg/dl": 1.0, "mg/l": 0.1, "g/l": 100.0}),  # protein
    "2890-2": ("mg/g", _PER_CREATININE),  # protein/creatinine
    "2889-4": ("mg/24h", {f"{u}{per}": f for u, f in (("mg", 1.0), ("g", 1000.0)) for per in _PER_DAY}),  # protein in a day
    "2965-2": ("ratio", _RATIO),  # specific gravity
    "5811-5": ("ratio", _RATIO),  # specific gravity, test strip
    "2756-5": ("pH", _PH),  # pH
    "5803-2": ("pH", _PH),  # pH, test strip
    # Other blood tests.
    "2857-1": ("ng/mL", _NG_ML),  # PSA, total
    "10886-0": ("ng/mL", _NG_ML),  # PSA, free
    "12841-3": ("%", _PERCENT),  # PSA, free/total
    "2324-2": ("U/L", _ENZYME),  # GGT
    "2157-6": ("U/L", _ENZYME),  # creatine kinase
    "2532-0": ("U/L", _ENZYME),  # lactate dehydrogenase
    "3040-3": ("U/L", _ENZYME),  # lipase
    "1798-8": ("U/L", _ENZYME),  # amylase
    "1968-7": ("mg/dL", _BILIRUBIN),  # bilirubin, direct
    # Clotting. Labs report either aPTT code.
    "5902-2": ("s", _SECONDS),  # prothrombin time
    "6301-6": ("INR", {"inr": 1.0, "{inr}": 1.0, **_RATIO}),  # INR
    "14979-9": ("s", _SECONDS),  # aPTT, platelet poor plasma
    "3173-2": ("s", _SECONDS),  # aPTT, blood
    "3255-7": ("mg/dL", {"mg/dl": 1.0, "g/l": 100.0}),  # fibrinogen
    "48065-7": ("ng/mL FEU", _ddimer("feu")),  # D-dimer, FEU
    "48066-5": ("ng/mL DDU", _ddimer("ddu")),  # D-dimer, DDU
    # Stool.
    "38445-3": ("ug/g", _STOOL_MASS),  # calprotectin
    "25907-7": ("ug/g", _STOOL_MASS),  # pancreatic elastase
    # Blood count, proteins and ammonia. Checked 23 Dec 2026, as the groups below. Ammonia in ug/dL is left out: LOINC has a code
    # of its own for it (22763-7), and labs count it as ammonia or as nitrogen, which differ.
    "17849-1": ("%", _PERCENT),  # reticulocytes, % of red cells, automated count
    "4679-7": ("%", _PERCENT),  # reticulocytes, %, no method named
    "60474-4": ("10^3/uL", {**_PER_UL_THOUSANDS, **dict.fromkeys(_PER_UL_MILLIONS, 1000.0)}),  # reticulocytes, absolute, automated count
    "14196-0": ("10^3/uL", {**_PER_UL_THOUSANDS, **dict.fromkeys(_PER_UL_MILLIONS, 1000.0)}),  # reticulocytes, absolute, no method named
    "4542-7": ("mg/dL", _APO),  # haptoglobin
    "2064-4": ("mg/dL", _APO),  # ceruloplasmin
    "2465-3": ("mg/dL", _APO),  # IgG
    "2458-8": ("mg/dL", _APO),  # IgA
    "2472-9": ("mg/dL", _APO),  # IgM
    "4485-9": ("mg/dL", _APO),  # complement C3
    "4498-2": ("mg/dL", _APO),  # complement C4
    "16362-6": ("umol/L", {"umol/l": 1.0}),  # ammonia, plasma
    # Tumor markers. The cancer antigens are in the assay's own unit, as LOINC has them. CEA and AFP in IU/mL have codes of their own.
    "2039-6": ("ng/mL", _NG_ML),  # CEA
    "1834-1": ("ng/mL", _NG_ML),  # AFP
    "53962-7": ("ng/mL", _NG_ML),  # AFP as a tumor marker
    "10334-1": ("U/mL", _ASSAY_U_ML),  # CA 125
    "24108-3": ("U/mL", _ASSAY_U_ML),  # CA 19-9
    "6875-9": ("U/mL", _ASSAY_U_ML),  # CA 15-3
    "17842-6": ("U/mL", _ASSAY_U_ML),  # CA 27.29
    # Drug levels. The time after a dose makes another code, so trough, peak, random and unnamed share no chart.
    "11253-2": ("ng/mL", _NG_ML),  # tacrolimus, whole blood
    "77348-1": ("ng/mL", _NG_ML),  # tacrolimus, whole blood, trough
    "3520-4": ("ng/mL", _NG_ML),  # cyclosporine, whole blood
    "53828-0": ("ng/mL", _NG_ML),  # cyclosporine, whole blood, trough
    "20578-1": ("ug/mL", _UG_ML),  # vancomycin
    "4092-3": ("ug/mL", _UG_ML),  # vancomycin, trough
    "4090-7": ("ug/mL", _UG_ML),  # vancomycin, peak
    "4091-5": ("ug/mL", _UG_ML),  # vancomycin, random
    "14334-7": ("mmol/L", _MMOL_L),  # lithium, monovalent
    "10535-3": ("ng/mL", {**_NG_ML, "nmol/l": 0.78094}),  # digoxin, 780.94 g/mol (Young: x 1.281)
    "4086-5": ("ug/mL", {**_UG_ML, "umol/l": 0.14421}),  # valproate, as valproic acid 144.21 g/mol (Young: x 6.934)
    "3968-5": ("ug/mL", {**_UG_ML, "umol/l": 0.25227}),  # phenytoin, 252.27 g/mol (Young: x 3.964)
    "3432-2": ("ug/mL", {**_UG_ML, "umol/l": 0.23627}),  # carbamazepine, 236.27 g/mol (Young: x 4.233)
    # IgE to one allergen: a code each (`lab_names.ALLERGENS` has LOINC's names). A class from 0 to 6 is another result and doesn't convert.
    **dict.fromkeys(("6206-7", "6106-9", "7258-7", "6276-0", "6248-9", "6242-2", "6246-3", "6082-2", "6273-7", "6136-6", "6019-4", "6718-1",
                     "6833-8", "6098-8", "6096-2", "6095-4", "6265-3", "6085-5", "15283-5", "6020-2"), ("kU/L", _ALLERGEN)),
}


# Spellings that always mean the same unit, folded in `unit_key` for every test. One that means it only for some tests ("K/uL",
# "M/mL", "kU/L") stays in those tests' own entries above.
_MICRO = re.compile(r"mc(?=g|iu|mol|l(?![a-z]))")  # mcg, mcIU, mcmol, mcL
_POWER = re.compile(r"^[x×]?10(?:(?:\^|\*{1,2}|e)(\d{1,2})|\((\d{1,2})\)|([⁰¹²³⁴⁵⁶⁷⁸⁹]{1,2}))(?!\d)")  # x10^3, 10*3, x10E3, x10(3), ×10³
_SUPERSCRIPT = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
_UNITS_PER = re.compile(r"^units?(?=/)")  # "unit/L" is "U/L". A U stays a U: whether it is international is the entry's to say
_GRAM = re.compile(r"(?:^|(?<=/))gm(?=/|$|cr)")  # gm/dL, mg/gm creat


def unit_key(unit: str | None) -> str:
    """One spelling per unit: `µIU/mL`, `uIU/ml` and `mcIU/mL`; `x10(3)/mcL`, `10*3/uL` and `10^3/uL`; `units/L` and `U/L`.

    A power whose superscript was lost ("103/uL") isn't folded, nor is a bare "units"."""
    u = (unit or "").strip().casefold().replace("µ", "u").replace("μ", "u").replace(" ", "").replace("[iu]", "iu")
    u = _GRAM.sub("g", _UNITS_PER.sub("u", _MICRO.sub("u", u)))
    return _POWER.sub(lambda m: "10^" + (m[1] or m[2] or m[3].translate(_SUPERSCRIPT)), u)


def factor(loinc: str | None, unit: str | None) -> tuple[str, float] | None:
    entry = UNITS.get(loinc or "")
    if not entry:
        return None
    std, factors = entry
    f = factors.get(unit_key(unit))
    return (std, f) if f is not None else None


def _in_full(said: str) -> str:
    """A number's text with its digits written out: "1e-05" is 0.00001."""
    return f"{Decimal(said):f}" if "e" in said else said


def number_words(value: float) -> str:
    """A number as a person reads it: every digit it has, never as a power, without the dust of a conversion
    (0.30000000000000004 is 0.3). A whole number has no such dust, so it keeps all its digits, and zero has no sign."""
    if value == 0:
        return "0"
    if float(value).is_integer():
        return f"{Decimal(repr(value)).to_integral_value():f}"
    return _in_full(f"{value:.15g}")


def _same_side(shown: float, std: float, limits: Iterable[float | None]) -> bool:
    """Whether the shown number stands to each limit, as that is shown, the way the stored one stands to the stored limit."""
    def side(a: float, b: float) -> int:
        return (a > b) - (a < b)

    return all(side(shown, float(number_words(at))) == side(std, at) for at in limits if at is not None)


def as_exact_as_printed(loinc: str | None, unit: str | None, raw: str | None, num: float | None, std: float,
                        limits: Iterable[float | None] = ()) -> float:
    """A converted value for a person to read, with no more decimals than the printed number supports: 76 umol/L is
    0.86 mg/dL, not 0.859712. A value that wasn't converted is returned as it is. Only for showing: `value_std` stays.

    `limits` are the bounds shown with the value. Rounding never carries it onto or over one: 1.30088 beside a limit of 1.3
    keeps the decimals that show it above (1.301), and all of them where nothing shorter does."""
    got = factor(loinc, unit)
    if not got or got[1] in (0, 1) or (num is None and not raw):
        return std
    limits = tuple(limits)
    step = got[1] * 10 ** -_decimals(raw, std if num is None else num)  # the printed number's last digit, in the standard unit
    for places in range(max(0, math.ceil(-math.log10(step) - 1e-9)), 16):
        if _same_side(shown := round(std, places), std, limits):
            return shown
    return std


def shown_value(loinc: str | None, unit: str | None, raw: str | None, num: float | None, std: float,
                limits: Iterable[float | None] = ()) -> str:
    """`as_exact_as_printed` in digits, which stand to each of the `limits` as the stored value does."""
    limits = tuple(limits)
    said = number_words(as_exact_as_printed(loinc, unit, raw, num, std, limits))
    return said if _same_side(float(said), std, limits) else _in_full(repr(std))


# ---- the passes -------------------------------------------------------------------


def _decimals(raw: str | None, value: float) -> int:
    m = re.search(r"[.,](\d+)", raw or "")
    return len(m.group(1)) if m else (0 if float(value).is_integer() else len(_in_full(repr(value)).partition(".")[2]))


def _same_value(a: sqlite3.Row, b: sqlite3.Row) -> bool:
    """Equal within the rounding of the less precise reading (5.4 and 5.40, 0.98 and 1.0), in standard units."""

    def half_step(r: sqlite3.Row) -> float:
        if r["source_kind"] == "fhir":
            return 0.0
        got = factor(r["loinc"], r["unit_raw"])
        return 0.5 * 10 ** -_decimals(r["value_raw"], r["value_num"]) * (got[1] if got else 1.0)

    return abs(a["value_std"] - b["value_std"]) <= max(half_step(a), half_step(b)) + 1e-9


def _rank(row: sqlite3.Row) -> tuple[int, int]:
    # Preserve existing source_kind ordering across reviewed/imported records (lab PDF/scan > FHIR > tabular > text);
    # only rows nobody looked at rank strictly below them.
    trust_rank = {"confirmed": 0, "imported": 0, "auto_read": 1, "not_checked": 1}.get(row["trust"], 2)
    kind = row["source_kind"]
    if kind == "fhir":
        src_rank = 1
    elif kind == "tabular":
        src_rank = 2
    elif kind == "text":
        src_rank = 3
    elif (row["doc_type"] or "").startswith("lab_"):
        src_rank = 0
    else:
        src_rank = 3
    return (trust_rank, src_rank)


def _overrides(conn: sqlite3.Connection) -> dict[frozenset, tuple[str, int]]:
    """The owner's last word on each pair of cached rows: frozenset of ids -> (decision, canonical id)."""
    out: dict[frozenset, tuple[str, int]] = {}
    named = rowkey.Resolver(conn, "lab_results")
    rows = conn.execute(
        "SELECT profile_id, payload FROM events WHERE kind = 'dedup_override' ORDER BY ts, day, machine, seq, id").fetchall()
    for pid, payload in rows:
        ev = json.loads(payload)
        a, b = (named.row_id(ev[side], pid) if isinstance(ev.get(side), dict) else None for side in ("a", "b"))
        if ev.get("decision") in ("separate", "same") and a is not None and b is not None and a != b:
            key = frozenset((a, b))
            out.pop(key, None)  # re-inserted, so the dict's order is the order of each pair's last word
            out[key] = (ev["decision"], a)
    return out


def apply(conn: sqlite3.Connection, root: Path) -> dict[str, int]:
    """Fill `loinc`, `loinc_source`, the standard units and `duplicate_of`. Returns counts."""
    from diagnoser import lab_names

    n = dict.fromkeys(COUNTS, 0)
    conn.execute("UPDATE lab_results SET value_std = NULL, unit_std = NULL, ref_low_std = NULL, ref_high_std = NULL, duplicate_of = NULL")
    conn.execute("UPDATE lab_results SET loinc = NULL, loinc_source = NULL WHERE loinc_source IN ('map', 'auto')")
    conn.execute("UPDATE lab_results SET loinc_source = 'record' WHERE loinc IS NOT NULL AND loinc_source IS NULL")
    loinc_map = load_map(root)
    undone = auto_undone(root)
    conn.execute("INSERT OR REPLACE INTO meta VALUES ('loinc_map', ?)", (_digest(loinc_map, undone),))
    others = lab_names.other_samples(conn)
    for rid, doc_id, name, specimen, unit, value_num in conn.execute(
        "SELECT id, doc_id, analyte_raw, specimen, unit_raw, value_num FROM lab_results WHERE loinc IS NULL ORDER BY id"
    ).fetchall():
        entry = map_entry(loinc_map, name, specimen, blank_ok=lab_names.blank_ok(name, specimen, unit, doc_id, others))
        if entry:
            conn.execute("UPDATE lab_results SET loinc = ?, loinc_source = 'map' WHERE id = ?", (loinc_map[entry], rid))
            n["loinc_mapped"] += 1
            continue
        auto = lab_names.auto_code(name, specimen, unit, has_num=(value_num is not None))
        if auto is not None:
            code = auto["loinc"]
            if (map_key(name, specimen), code) not in undone and (analyte_key(name), code) not in undone:
                conn.execute("UPDATE lab_results SET loinc = ?, loinc_source = 'auto' WHERE id = ?", (code, rid))
                n["loinc_auto"] += 1

    rows = conn.execute(
        "SELECT id, loinc, unit_raw, value_num, ref_low, ref_high FROM lab_results WHERE loinc IS NOT NULL AND value_num IS NOT NULL ORDER BY id"
    ).fetchall()
    for rid, code, unit, value, low, high in rows:
        got = factor(code, unit)
        if got is None:
            n["units_unknown"] += 1
            continue
        std, f = got
        conn.execute(
            "UPDATE lab_results SET value_std = ?, unit_std = ?, ref_low_std = ?, ref_high_std = ? WHERE id = ?",
            (value * f, std, None if low is None else low * f, None if high is None else high * f, rid),
        )
        n["units_standard"] += 1

    n["duplicates"] = _dedup(conn)
    return n


def _dedup(conn: sqlite3.Connection) -> int:
    before = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT r.id, r.doc_id, r.loinc, r.analyte_raw, r.specimen, r.comparator, r.value_raw, r.value_num, r.value_text,
                   r.value_std, r.unit_raw, r.trust, substr(r.collected_at, 1, 10) AS day,
                   d.profile_id, d.source_kind, d.doc_type, d.mapping,
                   ROW_NUMBER() OVER (PARTITION BY r.doc_id ORDER BY r.id) - 1 AS row
            FROM lab_results r JOIN documents d ON d.doc_id = r.doc_id
            ORDER BY r.id
            """
        ).fetchall()
    finally:
        conn.row_factory = before
    overrides = _overrides(conn)
    apart = [tuple(pair) for pair, (d, _) in overrides.items() if d == "separate"]

    code = {r["id"]: r["loinc"] for r in rows}
    parent = {r["id"]: r["id"] for r in rows}
    members = {r["id"]: {r["id"]} for r in rows}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def join(a: int, b: int) -> bool:
        """Merge two groups unless a `separate` pair, or two LOINC codes, would end up inside one (no joining around it
        through a third row): one printed name can be a blood test and a urine test."""
        ra, rb = find(a), find(b)
        if ra == rb:
            return True
        ga, gb = members[ra], members[rb]
        if any((x in ga and y in gb) or (x in gb and y in ga) for x, y in apart):
            return False
        if len({code[i] for i in ga | gb} - {None}) > 1:
            return False
        parent[rb] = ra
        members[ra] = ga | members.pop(rb)
        return True

    chosen: list[int] = []  # canonical ids the owner named, in event order
    for pair, (decision, canonical) in overrides.items():
        # Only while both have one code (a correction or the LOINC map can change it): else one hides behind another test.
        if decision == "same" and code[canonical] and len({code[i] for i in pair}) == 1 and join(*pair):
            chosen.append(canonical)

    groups: dict[tuple, list[sqlite3.Row]] = {}
    for r in rows:
        if r["value_std"] is not None and r["day"] and r["profile_id"] is not None:
            groups.setdefault((r["profile_id"], r["loinc"], r["day"], r["comparator"]), []).append(r)
    for rs in groups.values():
        for i, a in enumerate(rs):
            for b in rs[i + 1 :]:
                if a["doc_id"] != b["doc_id"] and _same_value(a, b):
                    join(a["id"], b["id"])

    # Cumulative exports from one mapping table repeat earlier rows, even when a test has no LOINC code yet.
    cum: dict[tuple, list[sqlite3.Row]] = {}
    for r in rows:
        if r["mapping"] and r["day"] and r["profile_id"] is not None:
            key = (r["profile_id"], r["mapping"], analyte_key(r["analyte_raw"]), r["day"], r["comparator"], unit_key(r["unit_raw"]))
            cum.setdefault(key, []).append(r)
    by_id = {r["id"]: r for r in rows}
    spec = {r["id"]: specimen_key(r["specimen"]) for r in rows}

    def alike(a: sqlite3.Row, b: sqlite3.Row) -> bool:
        if a["doc_id"] == b["doc_id"]:
            return False
        if a["value_num"] is not None and b["value_num"] is not None:
            tol = max(0.5 * 10 ** -_decimals(a["value_raw"], a["value_num"]), 0.5 * 10 ** -_decimals(b["value_raw"], b["value_num"]))
            return abs(a["value_num"] - b["value_num"]) <= tol + 1e-9
        if a["value_num"] is None and b["value_num"] is None:
            ta = (a["value_text"] or a["value_raw"] or "").strip()
            return bool(ta) and ta == (b["value_text"] or b["value_raw"] or "").strip()
        return False

    def join_specimen(a: int, b: int) -> None:
        """`join`, unless the two groups together would hold two specimens (blood and urine of one name)."""
        if len({spec[i] for i in members[find(a)] | members[find(b)]} - {""}) <= 1:
            join(a, b)

    def docs(x: int) -> set[str]:
        return {by_id[i]["doc_id"] for i in members[find(x)]}

    for rs in cum.values():
        # Rows of one specimen (or of none) first; then a row with none takes a specimen row only when every match
        # of it has the same specimen and the two groups don't already hold a row of each other's document.
        for i, a in enumerate(rs):
            for b in rs[i + 1 :]:
                if spec[a["id"]] == spec[b["id"]] and alike(a, b):
                    join_specimen(a["id"], b["id"])
        for a in rs:
            if spec[a["id"]]:
                continue
            matches = [b for b in rs if spec[b["id"]] and alike(a, b)]
            if len({spec[b["id"]] for b in matches}) != 1:
                continue
            for b in matches:
                if b["doc_id"] not in docs(a["id"]) and a["doc_id"] not in docs(b["id"]):
                    join_specimen(a["id"], b["id"])

    n = 0
    for root_id in sorted(members):
        group = members[root_id]
        if len(group) < 2:
            continue
        named = [c for c in chosen if c in group]
        canon = named[-1] if named else min((by_id[i] for i in group), key=lambda r: (_rank(r), r["doc_id"], r["row"]))["id"]
        for rid in sorted(group - {canon}):
            conn.execute("UPDATE lab_results SET duplicate_of = ? WHERE id = ?", (canon, rid))
            n += 1
    return n


def summary(counts: dict[str, int]) -> str:
    auto = counts.get("loinc_auto", 0)
    auto_note = f", {auto} matched automatically" if auto else ""
    return (
        f"Labs: {counts.get('loinc_mapped', 0)} mapped to LOINC by the map{auto_note}, {counts.get('units_standard', 0)} in standard units "
        f"({counts.get('units_unknown', 0)} unit(s) not in the table), {counts.get('duplicates', 0)} duplicate(s)."
    )
