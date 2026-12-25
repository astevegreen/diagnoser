"""Which code a printed test name suggests, for routine blood tests, hormones, antibodies, urine, drug levels and others (owner, 23 Dec 2026).

Suggestions only, as in `semen.py`: the LOINC map page (`mappings.page_model`) fills one in for the owner to save, change or
ignore; an agent's proposal for the same name wins, and nothing here writes the map.

**The specimen decides.** "Protein", "Creatinine" and "pH" are printed for blood and urine alike, and cortisol for saliva
too, so those names (`with_specimen`) are suggested only for rows whose recorded specimen is the code's. The other names
(`alone`) also work for rows that record none. A row that records another specimen never gets the code.
**A name that urine or another fluid often prints too gets nothing without a recorded specimen**, whatever its unit: "Glucose",
"Creatinine", "Sodium", "Calcium", "Albumin", "WBC", "RBC", "Neutrophils %". The unit can't settle it. Some are the same for both
(glucose in mg/dL, sodium in mmol/L), and a code saved for a bare name also covers every later row of that name with a specimen
of its own, so a urine "WBC" per uL would join the blood chart. Those names are suggested for the rows with no recorded specimen only
(`suggest(unrecorded=True)`, saved as `glucose|(none)`), with a note that says blood is assumed, and never where the report shows a
test on another sample (`other_samples`). Only the owner saves one; none is applied by itself. A name that says blood ("Glucose, Serum", "BUN") is enough.
So is one that another fluid prints only rarely ("Cholesterol", "Triglycerides", "Hemoglobin", "Ammonia", "Lithium"); its note says it is for blood.
**Whole blood:** "Blood" on most chemistry is how it was drawn. Where a bedside device measures whole blood (glucose, sodium,
creatinine and their like) and for drug levels, LOINC's separate codes matter, so those get a suggestion for serum or plasma only.
**A name that fits several codes** gets the usual one only when its note can say what it assumes (LDL as calculated, vitamin D as
the total, CRP as the standard test, a blood count as automated). A bare "eGFR" gets none: three equations are in use.
**The unit decides too:** a code is suggested only when every row with a number converts under it. So lipoprotein(a) in
mg/dL and in nmol/L get their own codes, and a D-dimer gets one only when its unit says FEU or DDU: the two differ about
twofold, and LOINC keeps them apart. A troponin in ng/L gets a code only when its name says high-sensitivity.
**A titer** ("1:80") is a dilution with no number to convert, so its name and specimen are enough (`titer`). It isn't charted.

LOINC names serum alone for some antibodies. The map holds serum and plasma as one specimen (`normalize.SPECIMENS`), so the
page shows LOINC's name and the owner decides.

Codes: LOINC names read on the NLM Clinical Tables LOINC search, 23 Dec 2026. The unit table is `normalize.UNITS`. No
reference ranges, and nothing here says what a result means.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from typing import NamedTuple

from diagnoser import normalize
from diagnoser.semen import name_key

# Specimens as `normalize.specimen_key` names them. "Blood" on a chemistry result is how it was drawn. Not so for clotting
# tests: LOINC has codes of their own for whole blood.
_BLOOD = frozenset({"serum or plasma", "blood"})
_SER_PLAS = frozenset({"serum or plasma"})  # LOINC has codes of their own for whole blood here
_PLASMA = frozenset({"serum or plasma", "platelet poor plasma", "citrated plasma", "plasma citrated", "ppp"})
_URINE = frozenset({"urine"})
_DAY_URINE = frozenset({"24 hour urine"})
_STOOL = frozenset({"stool"})


class Lab(NamedTuple):
    long_name: str  # LOINC's own
    specimens: frozenset[str]
    alone: tuple[str, ...]  # as reports print it, keyed by `semen.name_key`; enough when no specimen is recorded
    with_specimen: tuple[str, ...] = ()  # suggested only for a recorded specimen
    note: str = ""
    titer: bool = False  # printed as a dilution, so suggested without a row that holds a number
    clear: bool = False  # unambiguous (no method/assay/fluid/equation note); applied automatically in `rebuild`


_FLUIDS = "This code is for blood. If a report measures it in saliva, urine or another fluid, give that specimen its own code."
_FREE_T = ("This code names no method. LOINC has another code for a calculated value (103227-5), so give this one to names of one kind only. "
           + _FLUIDS)
_NO_CLASS = "This code names no antibody class. "
_OWN_UNIT = "LOINC gives no international unit for this test: each assay sets its own, so results of two assays don't compare. Give this code to names of one assay only."
_ONE_METHOD = "Assays for this antibody differ, so give this code to names of one assay only."
_HS = "High-sensitivity results have their own code ({}). A result in ng/L gets no suggestion unless its name says high-sensitivity."
_ONE_MAKER = " Troponin I assays differ between makers, so give this code to names of one assay only."
_NOT_HS = "For high-sensitivity assays only. Other results have their own code ({}) and never share a chart with these."
_BLOOD_COUNT = frozenset({"blood"})  # a blood count, A1c or sedimentation rate, and the drugs measured in whole blood
_AUTOMATED = "This code is for an automated count, as labs usually do it. A manual one has a code of its own."
_WHOLE = "This code is for serum or plasma. A whole-blood result, as from a bedside device, has a code of its own."
_LDL = ("This code is for a calculated LDL, the usual kind on a lipid panel. A name that doesn't say how it was measured is assumed to be one; "
        "a direct LDL has its own code (18262-6).")
_EGFR = "This code is for one equation ({}). Another equation gives another number and has its own code."
_VITAMIN_D = "This code is for D2 and D3 together. A name that doesn't say so is assumed to be that total; D3 alone has its own code (1989-3)."
_MARKER = "Assays for this marker differ between makers, so give this code to names of one assay only. " + _FLUIDS
_LEVEL = "This code names no time after the dose. A trough{} has its own code. "
_METHOD = "Labs measure it by immunoassay or mass spectrometry, which can differ, so give this code to names of one method only."
_TIMED = "Trough, peak, random and unnamed levels each have their own code and never share a chart."
_TOTAL_DRUG = "This code is for the total level. The free (unbound) level is another test."
_ALLERGEN = "This is IgE to one allergen, in kU/L. A class (0 to 6) has no unit and isn't charted. " + _ONE_METHOD
_DDIMER = "LOINC keeps FEU and DDU results apart. A result whose unit doesn't say which one doesn't chart."


def _serum(*names: str) -> tuple[str, ...]:
    """A name urine prints too, once it says serum or plasma."""
    return tuple(form for n in names for form in (f"{n} serum", f"serum {n}", f"{n} plasma", f"plasma {n}"))


def _cells(*names: str) -> tuple[Lab, Lab]:
    """A white cell's absolute count and its share of white cells. The bare name is printed for both, and in other fluids."""
    absolute = tuple(form for n in names for form in (f"{n} absolute", f"absolute {n}", f"{n} abs", f"abs {n}", f"{n} absolute count", f"absolute {n} count",
                                                      f"{n} auto absolute", f"{n} absolute auto"))
    either = tuple(form for n in names for form in (n, f"{n} auto"))
    cell = {"neutrophils": "Neutrophils", "lymphocytes": "Lymphocytes", "monocytes": "Monocytes", "eosinophils": "Eosinophils", "basophils": "Basophils"}[names[0]]
    return (Lab(f"{cell} [#/volume] in Blood by Automated count", _BLOOD_COUNT, (*absolute, *(("anc",) if cell == "Neutrophils" else ())), either, _AUTOMATED),
            Lab(f"{cell}/Leukocytes in Blood by Automated count", _BLOOD_COUNT, (), (*either, *(f"{n} relative" for n in names)), _AUTOMATED))


_NEUTROPHILS = _cells("neutrophils", "neutrophil", "neut")
_LYMPHOCYTES = _cells("lymphocytes", "lymphocyte", "lymphs", "lymph")
_MONOCYTES = _cells("monocytes", "monocyte", "mono", "monos")
_EOSINOPHILS = _cells("eosinophils", "eosinophil", "eos")
_BASOPHILS = _cells("basophils", "basophil", "baso", "basos")
_25_OH = ("vitamin d 25 hydroxy", "vitamin d 25 oh", "vit d 25 hydroxy", "vit d 25 oh", "25 hydroxyvitamin d", "25 hydroxy vitamin d", "25 oh vitamin d")

# One allergen's IgE: LOINC's name, the allergen's code on lab reports ("Peanut (F13) IgE", "F013-IgE Peanut"), the names that are enough
# by themselves, and those that need that code beside them because LOINC keeps several apart (silver and white birch).
ALLERGENS: dict[str, tuple[str, str, tuple[str, ...], tuple[str, ...]]] = {
    "6206-7": ("Peanut IgE Ab [Units/volume] in Serum", "f13", ("peanut",), ()),
    "6106-9": ("Egg white IgE Ab [Units/volume] in Serum", "f1", ("egg white",), ()),
    "7258-7": ("Cow milk IgE Ab [Units/volume] in Serum", "f2", ("cow milk", "cow s milk", "cows milk"), ("milk",)),
    "6276-0": ("Wheat IgE Ab [Units/volume] in Serum", "f4", ("wheat",), ()),
    "6248-9": ("Soybean IgE Ab [Units/volume] in Serum", "f14", ("soybean", "soy bean", "soy"), ()),
    "6242-2": ("Sesame Seed IgE Ab [Units/volume] in Serum", "f10", ("sesame seed", "sesame"), ()),
    "6246-3": ("Shrimp IgE Ab [Units/volume] in Serum", "f24", ("shrimp",), ()),
    "6082-2": ("Codfish IgE Ab [Units/volume] in Serum", "f3", ("codfish", "cod fish", "cod"), ()),
    "6273-7": ("Walnut IgE Ab [Units/volume] in Serum", "f256", ("walnut",), ()),
    "6136-6": ("Hazelnut IgE Ab [Units/volume] in Serum", "f17", ("hazelnut",), ()),
    "6019-4": ("Almond IgE Ab [Units/volume] in Serum", "f20", ("almond",), ()),
    "6718-1": ("Cashew nut IgE Ab [Units/volume] in Serum", "f202", ("cashew nut", "cashew"), ()),
    "6833-8": ("Cat dander IgE Ab [Units/volume] in Serum", "e1", ("cat dander",), ()),
    "6098-8": ("Dog dander IgE Ab [Units/volume] in Serum", "e5", ("dog dander",), ()),
    "6096-2": ("European house dust mite IgE Ab [Units/volume] in Serum", "d1", ("d pteronyssinus", "dermatophagoides pteronyssinus", "european house dust mite"), ()),
    "6095-4": ("American house dust mite IgE Ab [Units/volume] in Serum", "d2", ("d farinae", "dermatophagoides farinae", "american house dust mite"), ()),
    "6265-3": ("Timothy IgE Ab [Units/volume] in Serum", "g6", ("timothy grass", "timothy"), ()),
    "6085-5": ("Common Ragweed IgE Ab [Units/volume] in Serum", "w1", ("common ragweed", "ragweed common"), ("ragweed", "short ragweed", "ragweed short")),
    "15283-5": ("Silver Birch IgE Ab [Units/volume] in Serum", "t3", ("silver birch", "birch silver"), ("birch",)),
    "6020-2": ("Alternaria alternata IgE Ab [Units/volume] in Serum", "m6", ("alternaria alternata",), ("alternaria", "alternaria tenuis")),
}


def _allergen(long_name: str, code: str, names: tuple[str, ...], with_code: tuple[str, ...]) -> Lab:
    plain = (form for n in names for form in (f"{n} ige", f"ige {n}", f"{n} ige ab", f"{n} ige antibody"))
    padded = f"{code[0]}{int(code[1:]):03}"  # LabCorp's f013
    coded = (form for n in (*names, *with_code) for form in (f"{n} {code} ige", f"{n} ige {code}", f"{code} {n} ige", f"{padded} ige {n}"))
    return Lab(long_name, _BLOOD, (*plain, *coded), note=_ALLERGEN)


CODES: dict[str, Lab] = {
    # Blood count, A1c and sedimentation rate.
    "6690-2": Lab("Leukocytes [#/volume] in Blood by Automated count", _BLOOD_COUNT, ("wbc blood", "blood wbc"),
                  ("wbc", "wbcs", "wbc count", "wbc auto", "white blood cell count", "white blood cells", "white blood cell", "white blood cell count wbc",
                   "white blood cells wbc", "leukocytes", "leukocyte count"), _AUTOMATED),
    "789-8": Lab("Erythrocytes [#/volume] in Blood by Automated count", _BLOOD_COUNT, ("rbc blood", "blood rbc"),
                 ("rbc", "rbcs", "rbc count", "rbc auto", "red blood cell count", "red blood cells", "red blood cell", "red blood cell count rbc",
                  "red blood cells rbc", "erythrocytes", "erythrocyte count"), _AUTOMATED),
    "718-7": Lab("Hemoglobin [Mass/volume] in Blood", _BLOOD_COUNT, ("hemoglobin", "haemoglobin", "hgb", "hb", "hemoglobin hgb", "hemoglobin blood"), note=_FLUIDS),
    "4544-3": Lab("Hematocrit [Volume Fraction] of Blood by Automated count", _BLOOD_COUNT,
                  ("hematocrit", "haematocrit", "hct", "hematocrit hct", "hematocrit auto", "hematocrit blood"), note=_AUTOMATED),
    "787-2": Lab("MCV [Entitic mean volume] in Red Blood Cells by Automated count", _BLOOD_COUNT,
                 ("mcv", "mean corpuscular volume", "mean corpuscular volume mcv", "mcv auto"), note=_AUTOMATED),
    "785-6": Lab("MCH [Entitic mass] by Automated count", _BLOOD_COUNT,
                 ("mch", "mean corpuscular hemoglobin", "mean corpuscular hemoglobin mch", "mch auto"), note=_AUTOMATED),
    "786-4": Lab("MCHC [Entitic Mass/volume] in Red Blood Cells by Automated count", _BLOOD_COUNT,
                 ("mchc", "mean corpuscular hemoglobin concentration", "mean corpuscular hemoglobin concentration mchc", "mchc auto"), note=_AUTOMATED),
    "788-0": Lab("Erythrocyte [DistWidth] in Blood by Automated count", _BLOOD_COUNT,
                 ("rdw", "rdw cv", "red cell distribution width", "red cell distribution width rdw", "red blood cell distribution width", "rbc distribution width", "rdw auto"),
                 note="This code is for the RDW in percent (RDW-CV). " + _AUTOMATED),
    "777-3": Lab("Platelets [#/volume] in Blood by Automated count", _BLOOD_COUNT,
                 ("platelets", "platelet", "platelet count", "platelets auto", "platelet count auto", "plt", "plt count", "platelet count plt"), note=_AUTOMATED),
    "751-8": _NEUTROPHILS[0], "770-8": _NEUTROPHILS[1],
    "731-0": _LYMPHOCYTES[0], "736-9": _LYMPHOCYTES[1],
    "742-7": _MONOCYTES[0], "5905-5": _MONOCYTES[1],
    "711-2": _EOSINOPHILS[0], "713-8": _EOSINOPHILS[1],
    "704-7": _BASOPHILS[0], "706-2": _BASOPHILS[1],
    "17849-1": Lab("Reticulocytes/Erythrocytes in Blood by Automated count", _BLOOD_COUNT,
                   ("reticulocyte", "reticulocytes", "reticulocyte count", "retic", "retic count", "reticulocyte count automated", "reticulocyte count auto"), note=_AUTOMATED),
    "60474-4": Lab("Reticulocytes [#/volume] in Blood by Automated count", _BLOOD_COUNT,
                   ("reticulocyte", "reticulocytes", "reticulocyte count", "retic", "retic count", "reticulocyte count automated", "reticulocyte count auto",
                    "absolute reticulocyte", "absolute reticulocytes", "absolute reticulocyte count", "reticulocyte absolute", "reticulocytes absolute",
                    "reticulocyte count absolute", "absolute retic", "absolute retic count", "retic absolute"), note=_AUTOMATED),
    "4548-4": Lab("Hemoglobin A1c/Hemoglobin.total in Blood", _BLOOD_COUNT,
                  ("hemoglobin a1c", "haemoglobin a1c", "hba1c", "hb a1c", "hgb a1c", "a1c", "hemoglobin a1c hba1c", "hemoglobin a1c blood", "glycated hemoglobin a1c")),
    "30341-2": Lab("Erythrocyte [Sedimentation Rate] in Blood", _BLOOD_COUNT,
                   ("esr", "sed rate", "sedimentation rate", "erythrocyte sedimentation rate", "erythrocyte sedimentation rate esr", "sed rate esr", "esr sed rate"),
                   note="This code names no method. A result by the Westergren method has its own code (4537-7)."),
    "4537-7": Lab("Erythrocyte [Sedimentation Rate] in Blood by Westergren method", _BLOOD_COUNT,
                  ("esr westergren", "sed rate westergren", "sed rate by westergren", "sedimentation rate westergren", "erythrocyte sedimentation rate westergren",
                   "westergren esr", "westergren sed rate"), note="For names that say Westergren. Others have their own code (30341-2)."),
    # Metabolic panel and liver.
    "2345-7": Lab("Glucose [Mass/volume] in Serum or Plasma", _SER_PLAS, _serum("glucose"), ("glucose", "glucose random", "random glucose"),
                  "A glucose whose name says fasting has its own code (1558-6). " + _WHOLE),
    "1558-6": Lab("Fasting glucose [Mass/volume] in Serum or Plasma", _SER_PLAS,
                  ("fasting glucose", "glucose fasting", "fasting blood glucose", "fasting plasma glucose", "glucose fasting serum", "glucose fasting plasma"), note=_WHOLE),
    "3094-0": Lab("Urea nitrogen [Mass/volume] in Serum or Plasma", _SER_PLAS,
                  ("bun", "blood urea nitrogen", "blood urea nitrogen bun", "urea nitrogen bun", "bun blood urea nitrogen", *_serum("urea nitrogen", "bun")),
                  ("urea nitrogen",), _WHOLE),
    "2160-0": Lab("Creatinine [Mass/volume] in Serum or Plasma", _SER_PLAS, _serum("creatinine"), ("creatinine",), _WHOLE),
    "98979-8": Lab("Glomerular filtration rate [Volume Rate/Area] in Serum, Plasma or Blood by Creatinine-based formula (CKD-EPI 2021)/1.73 sq M", _BLOOD,
                   ("egfr ckd epi 2021", "egfr 2021 ckd epi", "egfr cr 2021 ckd epi", "egfr cr ckd epi 2021", "egfr creatinine ckd epi 2021", "egfr by ckd epi 2021",
                    "egfrcr ckd epi 2021", "estimated gfr ckd epi 2021", "gfr ckd epi 2021", "ckd epi 2021"), note=_EGFR.format("CKD-EPI 2021, from creatinine")),
    "62238-1": Lab("Glomerular filtration rate [Volume Rate/Area] in Serum, Plasma or Blood by Creatinine-based formula (CKD-EPI)/1.73 sq M", _BLOOD,
                   ("egfr ckd epi 2009", "egfr 2009 ckd epi", "egfr cr ckd epi 2009", "egfr creatinine ckd epi 2009", "estimated gfr ckd epi 2009", "gfr ckd epi 2009", "ckd epi 2009"),
                   note=_EGFR.format("CKD-EPI 2009, from creatinine")),
    "33914-3": Lab("Glomerular filtration rate [Volume Rate/Area] in Serum or Plasma by Creatinine-based formula (MDRD)/1.73 sq M", _BLOOD,
                   ("egfr mdrd", "egfr by mdrd", "estimated gfr mdrd", "gfr mdrd", "mdrd egfr", "mdrd gfr"), note=_EGFR.format("MDRD")),
    "2951-2": Lab("Sodium [Moles/volume] in Serum or Plasma", _SER_PLAS, _serum("sodium"), ("sodium", "sodium na"), _WHOLE),
    "2823-3": Lab("Potassium [Moles/volume] in Serum or Plasma", _SER_PLAS, _serum("potassium"), ("potassium", "potassium k"), _WHOLE),
    "2075-0": Lab("Chloride [Moles/volume] in Serum or Plasma", _SER_PLAS, _serum("chloride"), ("chloride", "chloride cl"), _WHOLE),
    "2028-9": Lab("Carbon dioxide, total [Moles/volume] in Serum or Plasma", _SER_PLAS,
                  ("carbon dioxide", "carbon dioxide total", "total carbon dioxide", "co2", "co2 total", "total co2", "carbon dioxide co2", *_serum("carbon dioxide", "co2")),
                  note="A result printed as bicarbonate (HCO3) has its own code (1963-8). " + _WHOLE),
    "1963-8": Lab("Bicarbonate [Moles/volume] in Serum or Plasma", _SER_PLAS, _serum("bicarbonate"), ("bicarbonate", "hco3", "bicarbonate hco3"),
                  "A result printed as carbon dioxide (CO2) has its own code (2028-9), and so has one from a blood gas."),
    "17861-6": Lab("Calcium [Mass/volume] in Serum or Plasma", _BLOOD, _serum("calcium", "calcium total"), ("calcium", "calcium total", "total calcium", "calcium ca"),
                   "This is total calcium. Ionized calcium is another test."),
    "2885-2": Lab("Protein [Mass/volume] in Serum or Plasma", _BLOOD, _serum("protein", "protein total", "total protein"), ("protein", "protein total", "total protein")),
    "1751-7": Lab("Albumin [Mass/volume] in Serum or Plasma", _BLOOD, _serum("albumin"), ("albumin",),
                  "An albumin from a protein electrophoresis has its own code (2862-1)."),
    "10834-0": Lab("Globulin [Mass/volume] in Serum by calculation", _BLOOD,
                   ("globulin", "globulin total", "total globulin", "globulin calculated", "globulin calc", "calculated globulin", "globulin serum"),
                   note="This code is for the calculated value (total protein less albumin), as metabolic panels print it."),
    "1759-0": Lab("Albumin/Globulin [Mass Ratio] in Serum or Plasma", _BLOOD, ("albumin globulin ratio", "a g ratio", "ag ratio", "albumin globulin", "albumin globulin a g ratio")),
    "1975-2": Lab("Bilirubin.total [Mass/volume] in Serum or Plasma", _BLOOD, ("bilirubin total", "total bilirubin", "t bili", "tbili", "bili total", *_serum("bilirubin")),
                  ("bilirubin",)),
    "6768-6": Lab("Alkaline phosphatase [Enzymatic activity/volume] in Serum or Plasma", _BLOOD,
                  ("alkaline phosphatase", "alk phos", "alp", "alkaline phosphatase alp", "alkaline phosphatase total", "alkaline phosphatase serum")),
    "1920-8": Lab("Aspartate aminotransferase [Enzymatic activity/volume] in Serum or Plasma", _BLOOD,
                  ("ast", "ast sgot", "sgot", "sgot ast", "aspartate aminotransferase", "aspartate aminotransferase ast", "aspartate transaminase", "ast aspartate aminotransferase")),
    "1742-6": Lab("Alanine aminotransferase [Enzymatic activity/volume] in Serum or Plasma", _BLOOD,
                  ("alt", "alt sgpt", "sgpt", "sgpt alt", "alanine aminotransferase", "alanine aminotransferase alt", "alanine transaminase", "alt alanine aminotransferase")),
    "16362-6": Lab("Ammonia [Moles/volume] in Plasma", _SER_PLAS, ("ammonia", "ammonia plasma", "plasma ammonia", "ammonia level", "ammonia nh3"),
                   note="This code is for plasma. A serum result has its own code (1841-6), and so has one in ug/dL (22763-7). " + _FLUIDS),
    # Lipids.
    "2093-3": Lab("Cholesterol [Mass/volume] in Serum or Plasma", _BLOOD, ("cholesterol", "cholesterol total", "total cholesterol", "cholesterol serum"), note=_FLUIDS),
    "2085-9": Lab("Cholesterol in HDL [Mass/volume] in Serum or Plasma", _BLOOD, ("hdl", "hdl cholesterol", "cholesterol hdl", "hdl c", "hdl chol", "hdl cholesterol hdl c")),
    "13457-7": Lab("Cholesterol in LDL [Mass/volume] in Serum or Plasma by calculation", _BLOOD,
                   ("ldl calculated", "ldl calc", "ldl cholesterol calculated", "ldl cholesterol calc", "ldl chol calc", "calculated ldl", "calculated ldl cholesterol",
                    "cholesterol ldl calculated", "ldl c calculated", "ldl", "ldl cholesterol", "cholesterol ldl", "ldl c", "ldl chol"), note=_LDL),
    "18262-6": Lab("Cholesterol in LDL [Mass/volume] in Serum or Plasma by Direct assay", _BLOOD,
                   ("ldl direct", "direct ldl", "ldl cholesterol direct", "direct ldl cholesterol", "ldl cholesterol direct assay", "ldl c direct", "cholesterol ldl direct",
                    "ldl chol direct"), note="For a name that says direct. A calculated LDL has its own code (13457-7)."),
    "43396-1": Lab("Cholesterol non HDL [Mass/volume] in Serum or Plasma", _BLOOD, ("non hdl cholesterol", "cholesterol non hdl", "non hdl", "non hdl c", "non hdl chol", "nonhdl cholesterol")),
    "13458-5": Lab("Cholesterol in VLDL [Mass/volume] in Serum or Plasma by calculation", _BLOOD,
                   ("vldl", "vldl cholesterol", "cholesterol vldl", "vldl calculated", "vldl cholesterol calculated", "vldl cholesterol calc", "vldl cholesterol cal", "vldl calc", "vldl c"),
                   note="This code is for a calculated VLDL. A name that doesn't say how it was measured is assumed to be one."),
    "2571-8": Lab("Triglyceride [Mass/volume] in Serum or Plasma", _BLOOD, ("triglycerides", "triglyceride", "triglycerides serum", "trig", "trigs"), note=_FLUIDS),
    # Thyroid. "3rd generation" gets none: LOINC has codes by detection limit.
    "3016-3": Lab("Thyrotropin [Units/volume] in Serum or Plasma", _BLOOD,
                  ("tsh", "thyroid stimulating hormone", "thyroid stimulating hormone tsh", "tsh thyroid stimulating hormone", "thyrotropin", "tsh serum",
                   "tsh w reflex to ft4", "tsh w reflex to free t4", "tsh with reflex to ft4", "tsh with reflex to free t4")),
    "3024-7": Lab("Thyroxine (T4) free [Mass/volume] in Serum or Plasma", _BLOOD,
                  ("free t4", "t4 free", "ft4", "free thyroxine", "thyroxine free", "thyroxine t4 free", "free t4 ft4", "t4 free direct", "free t4 direct"),
                  note="This code names no method. A result by equilibrium dialysis has its own code."),
    "3051-0": Lab("Triiodothyronine (T3) Free [Mass/volume] in Serum or Plasma", _BLOOD,
                  ("free t3", "t3 free", "ft3", "free triiodothyronine", "triiodothyronine free", "triiodothyronine t3 free", "free t3 ft3")),
    "3026-2": Lab("Thyroxine (T4) [Mass/volume] in Serum or Plasma", _BLOOD, ("t4", "t4 total", "total t4", "thyroxine", "thyroxine t4", "thyroxine total", "total thyroxine", "t4 thyroxine total"),
                  note="This is total T4. A free T4 has its own code (3024-7)."),
    "3053-6": Lab("Triiodothyronine (T3) [Mass/volume] in Serum or Plasma", _BLOOD,
                  ("t3", "t3 total", "total t3", "triiodothyronine", "triiodothyronine t3", "triiodothyronine total", "total triiodothyronine"),
                  note="This is total T3. A free T3 has its own code (3051-0)."),
    # Iron and vitamins.
    "2498-4": Lab("Iron [Mass/volume] in Serum or Plasma", _BLOOD, ("iron", "iron total", "total iron", "iron serum", "serum iron")),
    "2500-7": Lab("Iron binding capacity [Mass/volume] in Serum or Plasma", _BLOOD,
                  ("tibc", "total iron binding capacity", "iron binding capacity", "iron binding capacity total", "iron binding capacity tibc",
                   "total iron binding capacity tibc", "iron bind cap tibc"), note="This is the total (TIBC). The unsaturated one (UIBC) is another test."),
    "2502-3": Lab("Iron saturation [Mass Fraction] in Serum or Plasma", _BLOOD, ("iron saturation", "transferrin saturation", "iron sat", "tsat", "saturation iron")),
    "2276-4": Lab("Ferritin [Mass/volume] in Serum or Plasma", _BLOOD, ("ferritin", "ferritin serum", "serum ferritin", "ferritin level")),
    "62292-8": Lab("25-Hydroxyvitamin D3+25-Hydroxyvitamin D2 [Mass/volume] in Serum or Plasma", _BLOOD,
                   (*_25_OH, *(f"{n} total" for n in _25_OH), "vitamin d", "vitamin d total", "vitamin d total 25 hydroxy", "vitamin d total 25 oh", "total vitamin d 25 hydroxy",
                    "vitamin d 25 oh total ia"), note=_VITAMIN_D),
    "1989-3": Lab("25-hydroxyvitamin D3 [Mass/volume] in Serum or Plasma", _BLOOD,
                  ("25 hydroxyvitamin d3", "25 hydroxy vitamin d3", "25 oh vitamin d3", "vitamin d3 25 hydroxy", "vitamin d3 25 oh", "vitamin d 25 oh d3", "vitamin d 25 hydroxy d3"),
                  note="This code is for D3 alone. The total of D2 and D3 has its own code (62292-8)."),
    "2132-9": Lab("Cobalamin (Vitamin B12) [Mass/volume] in Serum or Plasma", _BLOOD,
                  ("vitamin b12", "vitamin b 12", "vit b12", "b12", "cobalamin", "vitamin b12 cobalamin", "vitamin b12 level", "vitamin b12 serum")),
    "2284-8": Lab("Folate [Mass/volume] in Serum or Plasma", _SER_PLAS, ("folate", "folic acid", "folate serum", "serum folate", "folic acid serum", "folate folic acid", "folate folic acid serum"),
                  note="This code is for serum or plasma. Folate in red cells or whole blood is another test."),
    # Minerals, urate, insulin and inflammation.
    "19123-9": Lab("Magnesium [Mass/volume] in Serum or Plasma", _SER_PLAS, _serum("magnesium"), ("magnesium", "magnesium mg"),
                   "This code is for serum or plasma. Magnesium in red cells or whole blood is another test."),
    "2777-1": Lab("Phosphate [Mass/volume] in Serum or Plasma", _BLOOD, _serum("phosphorus", "phosphate"),
                  ("phosphorus", "phosphate", "phosphorus inorganic", "inorganic phosphorus", "phosphate as phosphorus")),
    "3084-1": Lab("Urate [Mass/volume] in Serum or Plasma", _BLOOD, _serum("uric acid", "urate"), ("uric acid", "urate")),
    "20448-7": Lab("Insulin [Units/volume] in Serum or Plasma", _BLOOD, ("insulin", "insulin serum", "serum insulin", "insulin level", "insulin total"),
                   note="This code names no fast. An insulin whose name says fasting has its own code (27873-9)."),
    "1988-5": Lab("C reactive protein [Mass/volume] in Serum or Plasma", _BLOOD,
                  ("crp", "c reactive protein", "c reactive protein crp", "crp c reactive protein", "c reactive protein quant", "c reactive protein quantitative", "c reactive protein serum"),
                  note="A name that doesn't say high-sensitivity is assumed to be the standard test. A high-sensitivity one has its own code (30522-7)."),
    "30522-7": Lab("C reactive protein [Mass/volume] in Serum or Plasma by High sensitivity method", _BLOOD,
                   ("hs crp", "hscrp", "crp hs", "crp high sensitivity", "high sensitivity crp", "c reactive protein high sensitivity", "high sensitivity c reactive protein",
                    "c reactive protein hs", "hs c reactive protein", "c reactive protein high sensitivity hs crp", "crp high sensitive"),
                   note="For a name that says high-sensitivity. A standard CRP has its own code (1988-5)."),
    # Blood proteins. CSF prints IgG, IgA and IgM in mg/dL too.
    "4542-7": Lab("Haptoglobin [Mass/volume] in Serum or Plasma", _BLOOD, ("haptoglobin", "haptoglobin serum")),
    "2064-4": Lab("Ceruloplasmin [Mass/volume] in Serum or Plasma", _BLOOD, ("ceruloplasmin", "ceruloplasmin serum")),
    "2465-3": Lab("IgG [Mass/volume] in Serum or Plasma", _BLOOD, (*_serum("igg", "immunoglobulin g"), "immunoglobulin g qn serum"),
                  ("igg", "igg total", "total igg", "immunoglobulin g", "immunoglobulin g igg", "immunoglobulin g total"), "This is total IgG. A subclass, or IgG to one target, is another test."),
    "2458-8": Lab("IgA [Mass/volume] in Serum or Plasma", _BLOOD, (*_serum("iga", "immunoglobulin a"), "immunoglobulin a qn serum"),
                  ("iga", "iga total", "total iga", "immunoglobulin a", "immunoglobulin a iga", "immunoglobulin a total"), "This is total IgA. A subclass, or IgA to one target, is another test."),
    "2472-9": Lab("IgM [Mass/volume] in Serum or Plasma", _BLOOD, (*_serum("igm", "immunoglobulin m"), "immunoglobulin m qn serum"),
                  ("igm", "igm total", "total igm", "immunoglobulin m", "immunoglobulin m igm", "immunoglobulin m total"), "This is total IgM. IgM to one target is another test."),
    "4485-9": Lab("Complement C3 [Mass/volume] in Serum or Plasma", _BLOOD,
                  ("complement c3", "c3 complement", "c3", "complement c3 serum", "complement component c3", "complement component 3", "c3 complement serum"),
                  note="C3c, C3a and C3d are other tests with their own codes."),
    "4498-2": Lab("Complement C4 [Mass/volume] in Serum or Plasma", _BLOOD,
                  ("complement c4", "c4 complement", "c4", "complement c4 serum", "complement component c4", "complement component 4", "c4 complement serum"),
                  note="C4c, C4a and C4d are other tests with their own codes."),
    # Tumor markers.
    "2039-6": Lab("Carcinoembryonic Ag [Mass/volume] in Serum or Plasma", _BLOOD,
                  ("cea", "carcinoembryonic antigen", "carcinoembryonic antigen cea", "carcinoembryonic ag", "cea serum", "cea carcinoembryonic antigen"), note=_MARKER),
    "10334-1": Lab("Cancer Ag 125 [Units/volume] in Serum or Plasma", _BLOOD,
                   ("ca 125", "ca125", "cancer antigen 125", "cancer ag 125", "cancer antigen ca 125", "cancer antigen 125 ca 125", "ca 125 serum"), note=_MARKER),
    "24108-3": Lab("Cancer Ag 19-9 [Units/volume] in Serum or Plasma", _BLOOD,
                   ("ca 19 9", "ca19 9", "cancer antigen 19 9", "cancer ag 19 9", "carbohydrate antigen 19 9", "cancer antigen ca 19 9", "ca 19 9 serum"), note=_MARKER),
    "6875-9": Lab("Cancer Ag 15-3 [Units/volume] in Serum or Plasma", _BLOOD,
                  ("ca 15 3", "ca15 3", "cancer antigen 15 3", "cancer ag 15 3", "carbohydrate antigen 15 3", "cancer antigen ca 15 3", "ca 15 3 serum"), note=_MARKER),
    "17842-6": Lab("Cancer Ag 27-29 [Units/volume] in Serum or Plasma", _BLOOD,
                   ("ca 27 29", "ca27 29", "cancer antigen 27 29", "cancer ag 27 29", "cancer antigen ca 27 29", "ca 27 29 serum"), note=_MARKER),
    "1834-1": Lab("Alpha-1-Fetoprotein [Mass/volume] in Serum or Plasma", _BLOOD,
                  ("afp", "alpha fetoprotein", "alpha 1 fetoprotein", "alpha fetoprotein afp", "afp serum", "afp alpha fetoprotein"),
                  note="An AFP whose name says tumor marker has its own code (53962-7). " + _MARKER),
    "53962-7": Lab("Alpha-1-fetoprotein.tumor marker [Mass/volume] in Serum or Plasma", _BLOOD,
                   ("afp tumor marker", "alpha fetoprotein tumor marker", "afp serum tumor marker", "alpha fetoprotein afp tumor marker"),
                   note="For a name that says tumor marker. Another AFP has its own code (1834-1). " + _MARKER),
    # Drug levels. A bare "Vancomycin" in ug/mL is also how a culture prints the antibiotic, so without a specimen the name must say level.
    "11253-2": Lab("Tacrolimus [Mass/volume] in Blood", _BLOOD_COUNT,
                   ("tacrolimus", "tacrolimus level", "tacrolimus fk506", "tacrolimus fk 506", "fk506", "tacrolimus blood", "tacrolimus whole blood", "tacrolimus fk506 blood"),
                   note=_LEVEL.format(" (77348-1)") + _METHOD),
    "77348-1": Lab("Tacrolimus [Mass/volume] in Blood --trough", _BLOOD_COUNT, ("tacrolimus trough", "tacrolimus trough level", "tacrolimus level trough", "trough tacrolimus"), note=_METHOD),
    "3520-4": Lab("cycloSPORINE [Mass/volume] in Blood", _BLOOD_COUNT,
                  ("cyclosporine", "cyclosporine a", "ciclosporin", "cyclosporine level", "cyclosporine blood", "cyclosporine whole blood"), note=_LEVEL.format(" (53828-0)") + _METHOD),
    "53828-0": Lab("cycloSPORINE [Mass/volume] in Blood --trough", _BLOOD_COUNT,
                   ("cyclosporine trough", "cyclosporine trough level", "cyclosporine level trough", "cyclosporine a trough", "trough cyclosporine"), note=_METHOD),
    "20578-1": Lab("Vancomycin [Mass/volume] in Serum or Plasma", _SER_PLAS, ("vancomycin level", "vancomycin lvl", "vancomycin serum"), ("vancomycin",), _TIMED),
    "4092-3": Lab("Vancomycin [Mass/volume] in Serum or Plasma --trough", _SER_PLAS,
                  ("vancomycin trough", "vancomycin trough level", "vancomycin level trough", "trough vancomycin", "vancomycin tr"), note=_TIMED),
    "4090-7": Lab("Vancomycin [Mass/volume] in Serum or Plasma --peak", _SER_PLAS,
                  ("vancomycin peak", "vancomycin peak level", "vancomycin level peak", "peak vancomycin", "vancomycin pk"), note=_TIMED),
    "4091-5": Lab("Vancomycin [Mass/volume] in Serum or Plasma --random", _SER_PLAS,
                  ("vancomycin random", "vancomycin random level", "vancomycin level random", "random vancomycin"), note=_TIMED),
    "14334-7": Lab("Lithium [Moles/volume] in Serum or Plasma", _SER_PLAS, ("lithium", "lithium level", "lithium serum", "lithium lvl"),
                   note=_LEVEL.format(" (74806-1)") + _FLUIDS),
    "10535-3": Lab("Digoxin [Mass/volume] in Serum or Plasma", _SER_PLAS, ("digoxin", "digoxin level", "digoxin serum", "digoxin lvl"),
                   note="The free (unbound) level is another test."),
    "4086-5": Lab("Valproate [Mass/volume] in Serum or Plasma", _SER_PLAS,
                  ("valproic acid", "valproate", "valproic acid level", "valproic acid total", "valproic acid lvl", "valproic acid serum", "valproic acid depakote"),
                  note=_LEVEL.format(" (4088-1)") + _TOTAL_DRUG),
    "3968-5": Lab("Phenytoin [Mass/volume] in Serum or Plasma", _SER_PLAS,
                  ("phenytoin", "phenytoin level", "phenytoin total", "phenytoin lvl", "phenytoin serum", "phenytoin dilantin"), note=_LEVEL.format(" (74976-2)") + _TOTAL_DRUG),
    "3432-2": Lab("carBAMazepine [Mass/volume] in Serum or Plasma", _SER_PLAS,
                  ("carbamazepine", "carbamazepine level", "carbamazepine total", "carbamazepine lvl", "carbamazepine serum", "carbamazepine tegretol"),
                  note=_LEVEL.format(" (74973-9)") + _TOTAL_DRUG),
    **{code: _allergen(*a) for code, a in ALLERGENS.items()},
    # Hormones.
    "2986-8": Lab("Testosterone [Mass/volume] in Serum or Plasma", _BLOOD,
                  ("testosterone", "testosterone total", "total testosterone", "testosterone serum", "testosterone total ms", "testosterone total lc ms ms"),
                  note=_FLUIDS),
    "2991-8": Lab("Testosterone Free [Mass/volume] in Serum or Plasma", _BLOOD, ("free testosterone", "testosterone free"), note=_FREE_T),
    "2990-0": Lab("Testosterone.free+weakly bound [Mass/volume] in Serum or Plasma", _BLOOD,
                  ("bioavailable testosterone", "testosterone bioavailable", "testosterone free and weakly bound", "testosterone free weakly bound")),
    "13967-5": Lab("Sex hormone binding globulin [Moles/volume] in Serum or Plasma", _BLOOD,
                   ("shbg", "sex hormone binding globulin", "sex hormone binding globulin shbg", "sex horm binding glob serum")),
    "2243-4": Lab("Estradiol (E2) [Mass/volume] in Serum or Plasma", _BLOOD, ("estradiol", "estradiol e2", "e2", "oestradiol"),
                  note="A high-sensitivity estradiol has its own code (35384-7). " + _FLUIDS),
    "2839-9": Lab("Progesterone [Mass/volume] in Serum or Plasma", _BLOOD, ("progesterone",), note=_FLUIDS),
    "15067-2": Lab("Follitropin [Units/volume] in Serum or Plasma", _BLOOD,
                   ("fsh", "follicle stimulating hormone", "follicle stimulating hormone fsh", "fsh serum", "follitropin")),
    "10501-5": Lab("Lutropin [Units/volume] in Serum or Plasma", _BLOOD,
                   ("lh", "luteinizing hormone", "luteinising hormone", "luteinizing hormone lh", "lh serum", "lutropin")),
    "2842-3": Lab("Prolactin [Mass/volume] in Serum or Plasma", _BLOOD, ("prolactin",)),
    "38476-8": Lab("Mullerian inhibiting substance [Mass/volume] in Serum or Plasma", _BLOOD,
                   ("amh", "anti mullerian hormone", "anti mullerian hormone amh", "antimullerian hormone", "anti müllerian hormone")),
    "2143-6": Lab("Cortisol [Mass/volume] in Serum or Plasma", _BLOOD, ("cortisol serum", "serum cortisol"), ("cortisol", "cortisol total"),
                  "This code names no time of day; a morning sample has its own (9813-7)."),
    "2191-5": Lab("Dehydroepiandrosterone sulfate (DHEA-S) [Mass/volume] in Serum or Plasma", _BLOOD,
                  ("dhea s", "dheas", "dhea sulfate", "dhea sulphate", "dehydroepiandrosterone sulfate", "dhea so4"), note=_FLUIDS),
    "1668-3": Lab("17-Hydroxyprogesterone [Mass/volume] in Serum or Plasma", _BLOOD,
                  ("17 hydroxyprogesterone", "17 oh progesterone", "17 ohp", "17 alpha hydroxyprogesterone"), note=_FLUIDS),
    "2731-8": Lab("Parathyrin.intact [Mass/volume] in Serum or Plasma", _BLOOD,
                  ("pth", "pth intact", "intact pth", "parathyroid hormone", "parathyroid hormone intact")),
    # Heart risk.
    "1884-6": Lab("Apolipoprotein B [Mass/volume] in Serum or Plasma", _BLOOD, ("apob", "apo b", "apolipoprotein b", "apolipoprotein b apob")),
    "1869-7": Lab("Apolipoprotein A-I [Mass/volume] in Serum or Plasma", _BLOOD,
                  ("apoa1", "apo a1", "apo a 1", "apo a i", "apolipoprotein a1", "apolipoprotein a 1", "apolipoprotein a i")),
    "10835-7": Lab("Lipoprotein a [Mass/volume] in Serum or Plasma", _BLOOD, ("lipoprotein a", "lp a", "lipoprotein a lp a"),
                   note="Results in nmol/L have their own code (43583-4) and are never converted."),
    "43583-4": Lab("Lipoprotein a [Moles/volume] in Serum or Plasma", _BLOOD, ("lipoprotein a", "lp a", "lipoprotein a lp a"),
                   note="Results in mg/dL have their own code (10835-7) and are never converted."),
    "13965-9": Lab("Homocysteine [Moles/volume] in Serum or Plasma", _BLOOD,
                   ("homocysteine", "homocysteine total", "total homocysteine", "homocysteine cardiovascular", "homocyst e ine")),
    # Heart muscle and strain. Results in pmol/L have codes of their own in LOINC and are left without a suggestion.
    "10839-9": Lab("Troponin I.cardiac [Mass/volume] in Serum or Plasma", _SER_PLAS,
                   ("troponin i", "cardiac troponin i", "troponin i cardiac", "ctni"), note=_HS.format("89579-7") + _ONE_MAKER),
    "89579-7": Lab("Troponin I.cardiac [Mass/volume] in Serum or Plasma by High sensitivity method", _SER_PLAS,
                   ("troponin i high sensitivity", "high sensitivity troponin i", "troponin i high sensitive", "troponin i hs", "hs troponin i", "hs troponin i cardiac",
                    "high sensitivity cardiac troponin i", "cardiac troponin i high sensitivity", "hstni", "hs tni", "hs ctni"), note=_NOT_HS.format("10839-9") + _ONE_MAKER),
    "6598-7": Lab("Troponin T.cardiac [Mass/volume] in Serum or Plasma", _SER_PLAS,
                  ("troponin t", "cardiac troponin t", "troponin t cardiac", "ctnt"), note=_HS.format("67151-1")),
    "67151-1": Lab("Troponin T.cardiac [Mass/volume] in Serum or Plasma by High sensitivity method", _SER_PLAS,
                   ("troponin t high sensitivity", "high sensitivity troponin t", "troponin t high sensitive", "troponin t hs", "hs troponin t", "hs troponin t cardiac",
                    "high sensitivity cardiac troponin t", "cardiac troponin t high sensitivity", "hstnt", "hs tnt", "hs ctnt"), note=_NOT_HS.format("6598-7")),
    "30934-4": Lab("Natriuretic peptide B [Mass/volume] in Serum or Plasma", _SER_PLAS,
                   ("bnp", "b type natriuretic peptide", "brain natriuretic peptide", "b natriuretic peptide", "natriuretic peptide b", "b type natriuretic peptide bnp",
                    "brain natriuretic peptide bnp", "bnp b type natriuretic peptide"),
                   note="NT-proBNP is another test with its own code (33762-6)."),
    "33762-6": Lab("Natriuretic peptide.B prohormone N-Terminal [Mass/volume] in Serum or Plasma", _SER_PLAS,
                   ("nt probnp", "nt pro bnp", "ntprobnp", "n terminal pro bnp", "n terminal probnp", "nt pro b type natriuretic peptide",
                    "n terminal pro b type natriuretic peptide", "n terminal pro b type natriuretic peptide nt probnp", "nt pro brain natriuretic peptide"),
                   note="BNP is another test with its own code (30934-4)."),
    # Thyroid antibodies. TSI also comes in IU/L or as an index, which LOINC puts under one code (30567-2), so those get none.
    "8099-4": Lab("Thyroperoxidase Ab [Units/volume] in Serum or Plasma", _BLOOD,
                  ("tpo ab", "tpo antibody", "tpo antibodies", "tpoab", "anti tpo", "anti tpo ab", "anti tpo antibody", "anti tpo antibodies", "thyroid peroxidase ab",
                   "thyroid peroxidase antibody", "thyroid peroxidase antibodies", "thyroid peroxidase tpo ab", "thyroid peroxidase tpo antibody",
                   "thyroid peroxidase tpo antibodies", "thyroid peroxidase antibody tpo", "thyroid peroxidase antibodies tpo", "thyroperoxidase ab",
                   "thyroperoxidase antibody", "thyroperoxidase antibodies", "anti thyroid peroxidase", "anti thyroid peroxidase antibody",
                   "anti thyroid peroxidase antibodies"), note=_ONE_METHOD),
    "8098-6": Lab("Thyroglobulin Ab [Units/volume] in Serum or Plasma", _BLOOD,
                  ("thyroglobulin ab", "thyroglobulin antibody", "thyroglobulin antibodies", "tgab", "tg ab", "tg antibody", "anti thyroglobulin", "anti thyroglobulin ab",
                   "anti thyroglobulin antibody", "anti thyroglobulin antibodies", "antithyroglobulin ab", "antithyroglobulin antibody", "antithyroglobulin antibodies"),
                  note="Thyroglobulin itself is another test. " + _ONE_METHOD),
    "5385-0": Lab("Thyrotropin receptor Ab [Units/volume] in Serum", _BLOOD,
                  ("trab", "tsh receptor ab", "tsh receptor antibody", "tsh receptor antibodies", "tsh receptor antibody trab", "tsh receptor antibodies trab",
                   "thyrotropin receptor ab", "thyrotropin receptor antibody", "thyrotropin receptor antibodies", "trab tsh receptor antibody",
                   "anti tsh receptor antibody", "thyrotropin receptor ab serum"),
                  note="TSI, which measures only the stimulating ones, is another test. " + _ONE_METHOD),
    "30166-3": Lab("Thyroid stimulating immunoglobulins actual/normal in Serum", _BLOOD,
                   ("tsi", "thyroid stimulating immunoglobulin", "thyroid stimulating immunoglobulins", "thyroid stimulating immunoglobulin tsi",
                    "thyroid stimulating immunoglobulins tsi", "thyroid stim immunoglobulin", "tsi thyroid stimulating immunoglobulin"),
                   note="For results given as a percent of baseline. One in IU/L or an index doesn't compare with these."),
    # Other antibodies.
    "29953-7": Lab("Nuclear Ab [Titer] in Serum", _BLOOD,
                   ("ana titer", "antinuclear antibody titer", "antinuclear antibodies titer", "anti nuclear antibody titer", "ana ab titer", "antinuclear ab titer",
                    "antinuclear antibody ana titer", "antinuclear antibodies ana titer"),
                   note="This code names no method. LOINC has another for a titer by immunofluorescence (5048-4), so give this one to names of one kind only.", titer=True),
    "11572-5": Lab("Rheumatoid factor [Units/volume] in Serum or Plasma", _BLOOD,
                   ("rheumatoid factor", "rf", "rheumatoid factor rf", "rf rheumatoid factor", "rheumatoid factor quantitative", "rheumatoid factor quant"),
                   note=_NO_CLASS + "An IgM, IgG or IgA rheumatoid factor has its own. " + _ONE_METHOD),
    "53027-9": Lab("Cyclic citrullinated peptide Ab [Units/volume] in Serum", _BLOOD,
                   ("anti ccp", "ccp ab", "ccp antibody", "ccp antibodies", "anti ccp ab", "anti ccp antibody", "anti ccp antibodies", "cyclic citrullinated peptide ab",
                    "cyclic citrullinated peptide antibody", "cyclic citrullinated peptide antibodies", "cyclic citrullinated peptide ccp ab",
                    "cyclic citrullinated peptide ccp antibody", "anti cyclic citrullinated peptide", "anti cyclic citrullinated peptide antibody"),
                   note=_NO_CLASS + "An IgG one has its own (33935-8). " + _OWN_UNIT),
    "33935-8": Lab("Cyclic citrullinated peptide IgG Ab [Units/volume] in Serum or Plasma", _BLOOD,
                   ("ccp igg", "ccp ab igg", "ccp antibody igg", "ccp antibodies igg", "ccp igg ab", "ccp igg antibody", "anti ccp igg", "cyclic citrullinated peptide igg",
                    "cyclic citrullinated peptide ab igg", "cyclic citrullinated peptide antibody igg", "cyclic citrullinated peptide igg ab",
                    "cyclic citrullinated peptide ccp ab igg", "cyclic citrullinated peptide ccp antibody igg"), note=_OWN_UNIT),
    "5130-0": Lab("DNA double strand Ab [Units/volume] in Serum", _BLOOD,
                  ("anti dsdna", "anti ds dna", "dsdna ab", "ds dna ab", "dsdna antibody", "ds dna antibody", "dsdna antibodies", "ds dna antibodies", "anti dsdna ab",
                   "anti dsdna antibody", "anti dsdna antibodies", "anti ds dna antibody", "anti ds dna antibodies", "dna ds ab", "dna ds antibody", "anti dna ds ab",
                   "anti dna ds ab qn", "anti dna ds antibody", "double stranded dna ab", "double stranded dna antibody", "anti double stranded dna",
                   "anti double stranded dna antibody"),
                  note=_NO_CLASS + "An IgG one has its own (33800-4). " + _ONE_METHOD),
    "33800-4": Lab("DNA double strand IgG Ab [Units/volume] in Serum", _BLOOD,
                   ("anti dsdna igg", "anti ds dna igg", "dsdna igg", "ds dna igg", "dsdna ab igg", "ds dna ab igg", "dsdna antibody igg", "ds dna antibody igg",
                    "dsdna igg ab", "anti dsdna antibody igg", "double stranded dna ab igg", "double stranded dna antibody igg"), note=_ONE_METHOD),
    "31017-7": Lab("Tissue transglutaminase IgA Ab [Units/volume] in Serum", _BLOOD,
                   ("ttg iga", "ttg iga ab", "ttg iga antibody", "ttg ab iga", "ttg antibody iga", "anti ttg iga", "t transglutaminase iga", "t transglutaminase ttg iga",
                    "tissue transglutaminase iga", "tissue transglutaminase iga ab", "tissue transglutaminase iga antibody", "tissue transglutaminase ab iga",
                    "tissue transglutaminase antibody iga", "tissue transglutaminase antibodies iga", "tissue transglutaminase ttg iga",
                    "tissue transglutaminase ttg ab iga", "tissue transglutaminase ttg antibody iga", "anti tissue transglutaminase iga"), note=_OWN_UNIT),
    "19113-0": Lab("IgE [Units/volume] in Serum or Plasma", _BLOOD,
                   ("ige", "ige total", "total ige", "ige serum", "ige total serum", "immunoglobulin e", "immunoglobulin e ige", "immunoglobulin e total",
                    "total immunoglobulin e", "immunoglobulin e total serum"),
                   note="This is total IgE. An IgE to one allergen is another test, with a code for each allergen."),
    # Kidney and urine.
    "33863-2": Lab("Cystatin C [Mass/volume] in Serum or Plasma", _BLOOD, ("cystatin c",)),
    "3097-3": Lab("Urea nitrogen/Creatinine [Mass Ratio] in Serum or Plasma", _BLOOD, ("bun creatinine ratio", "bun creat ratio", "bun creatinine")),
    "9318-7": Lab("Albumin/Creatinine [Mass Ratio] in Urine", _URINE,
                  ("albumin creatinine ratio", "albumin creatinine ratio urine", "urine albumin creatinine ratio", "albumin creatinine ratio random urine",
                   "albumin creat ratio", "alb creat ratio", "acr", "uacr"), ("albumin creatinine",)),
    "14959-1": Lab("Microalbumin/Creatinine [Mass Ratio] in Urine", _URINE,
                   ("microalbumin creatinine ratio", "microalbumin creat ratio", "microalb creat ratio", "microalbumin creatinine ratio random urine"),
                   ("microalbumin creatinine",)),
    "1754-1": Lab("Albumin [Mass/volume] in Urine", _URINE, ("albumin urine", "urine albumin"), ("albumin",)),
    "14957-5": Lab("Microalbumin [Mass/volume] in Urine", _URINE, ("microalbumin", "microalbumin urine", "urine microalbumin")),
    "2161-8": Lab("Creatinine [Mass/volume] in Urine", _URINE, ("creatinine urine", "urine creatinine", "creatinine random urine"), ("creatinine",)),
    "2888-6": Lab("Protein [Mass/volume] in Urine", _URINE, ("protein urine", "urine protein", "protein total random urine"),
                  ("protein", "protein total", "total protein")),
    "2890-2": Lab("Protein/Creatinine [Mass Ratio] in Urine", _URINE,
                  ("protein creatinine ratio", "protein creat ratio", "urine protein creatinine ratio", "protein creatinine ratio urine", "upcr"),
                  ("protein creatinine",)),
    "2889-4": Lab("Protein [Mass/time] in 24 hour Urine", _DAY_URINE,
                  ("protein 24 hour urine", "protein total 24 hour urine", "24 hour urine protein", "protein 24 hr urine", "protein 24h urine"),
                  ("protein", "protein total", "total protein", "protein 24 hour", "protein 24 hr", "protein 24h")),
    "2965-2": Lab("Specific gravity of Urine", _URINE, ("specific gravity urine", "urine specific gravity"), ("specific gravity", "sp gravity", "sg")),
    "2756-5": Lab("pH of Urine", _URINE, ("ph urine", "urine ph"), ("ph",)),
    # Other blood tests.
    "2857-1": Lab("Prostate specific Ag [Mass/volume] in Serum or Plasma", _BLOOD,
                  ("psa", "psa total", "total psa", "prostate specific antigen", "prostate specific ag", "prostate specific antigen psa")),
    "10886-0": Lab("Prostate Specific Ag Free [Mass/volume] in Serum or Plasma", _BLOOD, ("free psa", "psa free")),
    "12841-3": Lab("Prostate Specific Ag Free/Prostate specific Ag.total in Serum or Plasma", _BLOOD, ("free psa", "psa free", "free psa ratio")),
    "2324-2": Lab("Gamma glutamyl transferase [Enzymatic activity/volume] in Serum or Plasma", _BLOOD,
                  ("ggt", "ggtp", "gamma gt", "gamma glutamyl transferase", "gamma glutamyltransferase", "gamma glutamyl transferase ggt",
                   "gamma glutamyl transpeptidase")),
    "2157-6": Lab("Creatine kinase [Enzymatic activity/volume] in Serum or Plasma", _BLOOD,
                  ("ck", "cpk", "ck total", "total ck", "creatine kinase", "creatine kinase total", "creatine kinase ck", "creatine phosphokinase")),
    "2532-0": Lab("Lactate dehydrogenase [Enzymatic activity/volume] in Serum or Plasma", _BLOOD,
                  ("ldh", "ld", "lactate dehydrogenase", "lactate dehydrogenase ldh", "lactic dehydrogenase"), note=_FLUIDS),
    "3040-3": Lab("Lipase [Enzymatic activity/volume] in Serum or Plasma", _BLOOD, ("lipase",)),
    "1798-8": Lab("Amylase [Enzymatic activity/volume] in Serum or Plasma", _BLOOD, ("amylase",), note=_FLUIDS),
    "1968-7": Lab("Bilirubin.direct [Mass/volume] in Serum or Plasma", _BLOOD, ("bilirubin direct", "direct bilirubin")),
    # Clotting.
    "5902-2": Lab("Prothrombin time (PT)", _PLASMA, ("pt", "prothrombin time", "prothrombin time pt", "protime")),
    "6301-6": Lab("INR in Platelet poor plasma by Coagulation assay", _PLASMA, ("inr", "pt inr", "international normalized ratio"),
                  note="A fingerstick or whole-blood INR has its own code (34714-6)."),
    "14979-9": Lab("aPTT in Platelet poor plasma by Coagulation assay", _PLASMA,
                   ("aptt", "ptt", "ptt activated", "activated partial thromboplastin time", "partial thromboplastin time", "partial thromboplastin time activated")),
    "3255-7": Lab("Fibrinogen [Mass/volume] in Platelet poor plasma by Coagulation assay", _PLASMA, ("fibrinogen", "fibrinogen activity")),
    "48065-7": Lab("Fibrin D-dimer FEU [Mass/volume] in Platelet poor plasma", _PLASMA, ("d dimer", "d dimer quantitative", "d dimer quant"), note=_DDIMER),
    "48066-5": Lab("Fibrin D-dimer DDU [Mass/volume] in Platelet poor plasma", _PLASMA, ("d dimer", "d dimer quantitative", "d dimer quant"), note=_DDIMER),
    # Stool.
    "38445-3": Lab("Calprotectin [Mass/mass] in Stool", _STOOL,
                   ("calprotectin", "fecal calprotectin", "faecal calprotectin", "calprotectin fecal", "calprotectin stool", "stool calprotectin")),
    "25907-7": Lab("Elastase.pancreatic [Mass/mass] in Stool", _STOOL,
                   ("pancreatic elastase", "pancreatic elastase 1", "fecal elastase", "elastase fecal", "faecal elastase", "elastase stool",
                    "pancreatic elastase fecal"), ("elastase", "elastase 1")),
}


def _named(key: str, specimen: str) -> set[str]:
    """The codes a printed name can stand for on a result of this specimen ("" for none), before its unit is looked at."""
    if not specimen:
        return {code for code, lab in CODES.items() if key in lab.alone}
    return {code for code, lab in CODES.items() if specimen in lab.specimens and (key in lab.alone or key in lab.with_specimen)}


# Entries with no caveat note are marked clear for automatic per-row coding in `rebuild`; any entry with a note
# assumes something (fluid, method, assay, equation, timing, or calculation) and stays suggestion-only.
CODES = {code: lab._replace(clear=True) if not lab.note else lab for code, lab in CODES.items()}


def auto_code(name: str | None, specimen: str | None, unit: str | None, *, has_num: bool) -> dict | None:
    """The single clear LOINC code for one lab row (offline, never writes `loinc_map.json`), or None."""
    key = name_key(name)
    if not key:
        return None
    sp = normalize.specimen_key(specimen)
    fits = [
        c for c in _named(key, sp)
        if CODES[c].clear and (normalize.factor(c, unit) is not None if has_num else CODES[c].titer)
    ]
    return {"loinc": fits[0], "long_name": CODES[fits[0]].long_name} if len(fits) == 1 else None


# Names shared with urine whose code is suggested for rows with no recorded specimen, blood assumed. Not vancomycin (a culture prints
# it as an antibiotic) or cortisol (often measured in saliva).
_ASSUMED = {code: lab.with_specimen for code, lab in CODES.items()
            if lab.with_specimen and lab.specimens <= _BLOOD and code not in ("20578-1", "2143-6")}
_SHARED = frozenset(n for names in _ASSUMED.values() for n in names)
_ASSUMES = ("The report doesn't say what was sampled, so this assumes blood. Leave it out if the result is from urine or another fluid. "
            "Only results with no specimen recorded take this code.")
_URINE_TOO = {"6690-2": {"/ul", "cells/ul"}}  # units an automated urine count prints as well, so such a row is left out

# What shows that a report holds a test on something other than blood drawn for the lab.
_BLOOD_WORDS = {"blood", "serum", "plasma", "venous"}
_SAMPLE_WORDS = {
    "urine", "urinary", "urinalysis", "urinalyses", "ua", "ur", "u", "semen", "seminal", "sperm", "ejaculate", "csf", "cerebrospinal", "saliva", "salivary",
    "sputum", "stool", "fecal", "faecal", "feces", "faeces", "fluid", "synovial", "pleural", "peritoneal", "ascitic", "ascites", "pericardial", "amniotic",
    "dialysate", "swab", "arterial",
}
_LINE_WORDS = {
    # Lines of a urinalysis or its microscopy, some shared with other fluids or a blood gas.
    "urobilinogen", "nitrite", "nitrites", "ketone", "ketones", "cast", "casts", "crystals", "bacteria", "mucus", "mucous", "yeast", "epithelial",
    "squamous", "hyaline", "clarity", "turbidity", "appearance", "color", "colour", "microalbumin", "ph", "sg", "po2", "pco2",
    # Lines of a drug screen, which is mostly run on urine.
    "metabolite", "metabolites", "cannabinoid", "cannabinoids", "thc", "opiate", "opiates", "oxycodone", "fentanyl", "cocaine", "amphetamine", "amphetamines",
    "methamphetamine", "benzodiazepine", "benzodiazepines", "barbiturate", "barbiturates", "phencyclidine", "pcp", "mdma",
}
_OTHER_NAMES = re.compile(r"\b(?:(?:leukocytes?|leuk|leuko|wbc) esterase|(?:specific|sp) gravity|drugs? (?:of abuse|screen)"
                          r"|(?:prot|protein|alb|albumin|calcium|sodium|potassium|chloride|uric acid|phosphorus|magnesium)\b.*\b(?:creat|creatinine|crea))\b")
_OTHER_UNIT = re.compile(r"[hl]pf|field|/24|/d(?:ay)?$|creat|/gcr|^[mu]?g/m?g$|^mg/mmol$|^(?:leu|ery|rbc|wbc)/|^(?:eu|e\.u\.|ehrlich)")
# In a note's own words, only what names a sample: "stool" or "fluid" alone is as often a symptom.
_OTHER_TEXT = re.compile(r"\b(?:urine|urinary|urinalys[ie]s|csf|cerebrospinal|semen|saliva|sputum|(?:synovial|pleural|peritoneal|ascitic|pericardial|amniotic|body) fluid"
                         r"|stool (?:sample|specimen|test|culture))\b", re.IGNORECASE)
_STRIP = re.compile(r"(?:neg(?:ative)?|normal|trace|small|moderate|large|few|rare|many|occasional|none|not seen)\b.*|\+*\d?\+*|\d+\s*(?:-|\u2013|to)\s*\d+",
                    re.IGNORECASE)  # how a test strip or a microscope count reads


def _names_sample(text: str | None) -> bool:
    return bool(set(normalize.analyte_key(text).split()) & _SAMPLE_WORDS)


def _not_blood(specimen: str | None) -> bool:
    words = set(normalize.specimen_key(specimen).split())
    return bool(words) and (not words & _BLOOD_WORDS or bool(words & _SAMPLE_WORDS))


def _shows_other(name: str | None, specimen: str | None, unit: str | None, text: str | None) -> bool:
    """Whether one lab row is of a sample other than blood, or a line such reports print. `text` is a result with no number."""
    if normalize.specimen_key(specimen):
        return _not_blood(specimen)
    key, printed = name_key(name), normalize.unit_key(unit)
    if set(key.split()) & (_SAMPLE_WORDS | _LINE_WORDS) or _OTHER_NAMES.search(key) or _OTHER_UNIT.search(printed):
        return True
    if key in _SHARED:  # a test strip's words, or a unit none of the name's blood codes takes ("Protein" in mg/dL)
        blood = [c for c, names in _ASSUMED.items() if key in names]
        return bool(text and _STRIP.fullmatch(text.strip())) or bool(printed) and all(normalize.factor(c, unit) is None for c in blood)
    codes = _named(key, "")
    return bool(codes) and not any(CODES[c].specimens & _BLOOD for c in codes)


def other_samples(conn: sqlite3.Connection) -> set[str]:
    """The documents that show a test on urine or another sample, by any row's specimen, name, unit or test-strip result, by a culture,
    a measurement, a procedure or a note, and those with rows still held for review, which could show one. Their rows with no recorded
    specimen could be of that sample, so no `(none)` map entry reaches them (`blank_ok`)."""
    out = {r[0] for r in conn.execute("SELECT doc_id FROM documents WHERE held_rows > 0")}
    out |= {r[0] for r in conn.execute("SELECT doc_id, analyte_raw, specimen, unit_raw, CASE WHEN value_num IS NULL THEN COALESCE(value_text, value_raw) END FROM lab_results")
            if _shows_other(*tuple(r)[1:])}
    for table, printed in (("cultures", "COALESCE(specimen, test, 'not recorded')"), ("susceptibilities", "COALESCE(specimen, 'not recorded')")):
        out |= {r[0] for r in conn.execute(f"SELECT doc_id, {printed} FROM {table}") if _not_blood(r[1])}
    for table, printed in (("measurements", "COALESCE(section, '') || ' ' || name"), ("procedures", "COALESCE(specimen, '') || ' ' || name"),
                           ("notes", "COALESCE(section, '')")):
        out |= {r[0] for r in conn.execute(f"SELECT doc_id, {printed} FROM {table}") if _names_sample(r[1])}
    return out | {r[0] for r in conn.execute("SELECT doc_id, text FROM notes") if _OTHER_TEXT.search(r[1])}


def blank_ok(name: str | None, specimen: str | None, unit: str | None, doc_id: str, others: set[str]) -> bool:
    """Whether a `(none)` map entry may reach a row: it records no specimen, its report is not in `others` (`other_samples`), and its
    unit isn't one a urine count of that name prints too."""
    if normalize.specimen_key(specimen) or doc_id in others:
        return False
    key, printed = name_key(name), normalize.unit_key(unit)
    return not any(printed in units and key in _ASSUMED[code] for code, units in _URINE_TOO.items())


def suggest(name: str | None, specimens: Iterable[str | None], units: Iterable[str | None], *, any_specimen: bool,
            unrecorded: bool = False) -> dict | None:
    """The one code that fits a test name's rows, from the specimens they record and the units of those with a number.

    `any_specimen`: the code would be saved for the name whatever the specimen, so the name has to be enough by itself.
    `unrecorded`: it would be saved only for the name's rows with no recorded specimen (the caller leaves out those from
    `other_samples`), so a name urine prints too gets its blood code, with a note that says blood is assumed."""
    key, units, codes = name_key(name), list(units), set(CODES)
    if unrecorded and not _named(key, ""):
        fits = [c for c, names in _ASSUMED.items() if key in names and units and all(normalize.factor(c, u) for u in units)]
        if len(fits) != 1 or any(normalize.unit_key(u) in _URINE_TOO.get(fits[0], ()) for u in units):
            return None
        return {"loinc": fits[0], "long_name": CODES[fits[0]].long_name, "note": f"{_ASSUMES} {CODES[fits[0]].note}".strip()}
    for sp in {*(normalize.specimen_key(s) for s in specimens), *([""] if any_specimen else [])}:
        codes &= _named(key, sp)
    fits = [c for c in codes if (units or CODES[c].titer) and all(normalize.factor(c, u) for u in units)]
    return {"loinc": fits[0], "long_name": CODES[fits[0]].long_name, "note": CODES[fits[0]].note} if len(fits) == 1 else None
