"""Which code a printed test name suggests, for hormones, heart risk, urine, clotting, stool and other tests (owner, 23 Dec 2026).

Suggestions only, as in `semen.py`: the LOINC map page (`mappings.page_model`) fills one in for the owner to save, change or
ignore; an agent's proposal for the same name wins, and nothing here writes the map.

**The specimen decides.** "Protein", "Creatinine" and "pH" are printed for blood and urine alike, and cortisol for saliva
too, so those names (`with_specimen`) are suggested only for rows whose recorded specimen is the code's. The other names
(`alone`) also work for rows that record none. A row that records another specimen never gets the code.
**The unit decides too:** a code is suggested only when every row with a number converts under it. So lipoprotein(a) in
mg/dL and in nmol/L get their own codes, and a D-dimer gets one only when its unit says FEU or DDU: the two differ about
twofold, and LOINC keeps them apart.

Codes: LOINC names read on the NLM Clinical Tables LOINC search, 23 Dec 2026. The unit table is `normalize.UNITS`. No
reference ranges, and nothing here says what a result means.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple

from diagnoser import normalize
from diagnoser.semen import name_key

# Specimens as `normalize.specimen_key` names them. "Blood" on a chemistry result is how it was drawn. Not so for clotting
# tests: LOINC has codes of their own for whole blood.
_BLOOD = frozenset({"serum or plasma", "blood"})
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


_FLUIDS = "This code is for blood. If a report measures it in saliva, urine or another fluid, give that specimen its own code."
_FREE_T = ("This code names no method. LOINC has another code for a calculated value (103227-5), so give this one to names of one kind only. "
           + _FLUIDS)
_DDIMER = "LOINC keeps FEU and DDU results apart. A result whose unit doesn't say which one doesn't chart."

CODES: dict[str, Lab] = {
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


def suggest(name: str | None, specimens: Iterable[str | None], units: Iterable[str | None], *, any_specimen: bool) -> dict | None:
    """The one code that fits a test name's rows, from the specimens they record and the units of those with a number.

    `any_specimen`: the code would be saved for the name whatever the specimen, so the name has to be enough by itself."""
    key, units, codes = name_key(name), list(units), set(CODES)
    for sp in {*(normalize.specimen_key(s) for s in specimens), *([""] if any_specimen else [])}:
        codes &= _named(key, sp)
    fits = [c for c in codes if units and all(normalize.factor(c, u) for u in units)]
    return {"loinc": fits[0], "long_name": CODES[fits[0]].long_name, "note": CODES[fits[0]].note} if len(fits) == 1 else None
