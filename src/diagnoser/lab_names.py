"""Which code a printed test name suggests, for hormones, heart tests, antibodies, urine, clotting, stool and other tests (owner, 23 Dec 2026).

Suggestions only, as in `semen.py`: the LOINC map page (`mappings.page_model`) fills one in for the owner to save, change or
ignore; an agent's proposal for the same name wins, and nothing here writes the map.

**The specimen decides.** "Protein", "Creatinine" and "pH" are printed for blood and urine alike, and cortisol for saliva
too, so those names (`with_specimen`) are suggested only for rows whose recorded specimen is the code's. The other names
(`alone`) also work for rows that record none. A row that records another specimen never gets the code.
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


_FLUIDS = "This code is for blood. If a report measures it in saliva, urine or another fluid, give that specimen its own code."
_FREE_T = ("This code names no method. LOINC has another code for a calculated value (103227-5), so give this one to names of one kind only. "
           + _FLUIDS)
_NO_CLASS = "This code names no antibody class. "
_OWN_UNIT = "LOINC gives no international unit for this test: each assay sets its own, so results of two assays don't compare. Give this code to names of one assay only."
_ONE_METHOD = "Assays for this antibody differ, so give this code to names of one assay only."
_HS = "High-sensitivity results have their own code ({}). A result in ng/L gets no suggestion unless its name says high-sensitivity."
_ONE_MAKER = " Troponin I assays differ between makers, so give this code to names of one assay only."
_NOT_HS = "For high-sensitivity assays only. Other results have their own code ({}) and never share a chart with these."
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


def suggest(name: str | None, specimens: Iterable[str | None], units: Iterable[str | None], *, any_specimen: bool) -> dict | None:
    """The one code that fits a test name's rows, from the specimens they record and the units of those with a number.

    `any_specimen`: the code would be saved for the name whatever the specimen, so the name has to be enough by itself."""
    key, units, codes = name_key(name), list(units), set(CODES)
    for sp in {*(normalize.specimen_key(s) for s in specimens), *([""] if any_specimen else [])}:
        codes &= _named(key, sp)
    fits = [c for c in codes if (units or CODES[c].titer) and all(normalize.factor(c, u) for u in units)]
    return {"loinc": fits[0], "long_name": CODES[fits[0]].long_name, "note": CODES[fits[0]].note} if len(fits) == 1 else None
