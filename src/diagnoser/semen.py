"""Semen analysis: which code each printed test name suggests, and whether a report is a semen analysis (owner, 23 Dec 2026).

Suggestions only. The LOINC map page (`mappings.page_model`) fills one in for the owner to save, change or ignore; an
agent's proposal for the same name wins, and nothing here writes the map.

**A name is never enough by itself when other specimens use it too.** "Volume", "pH" and "WBC" are printed on urine
and blood reports, so they are suggested for the rows whose recorded specimen is semen, and saved under that specimen
(`volume|semen`). Only a name that says sperm, semen or ejaculate is suggested for rows with no recorded specimen.
**The unit decides too:** a code is suggested only when every row with a number converts under it, so "Sperm count" is
the concentration in million/mL and the total in million, and "WBC" counted per high power field gets no suggestion.

Codes: LOINC names and units read on the NLM Clinical Tables LOINC search, 23 Dec 2026, whose names mark a deprecated
code. The unit table is `normalize.UNITS`. No reference ranges, and nothing here says what a result means.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple

from diagnoser import normalize

SPECIMEN = "semen"


class Code(NamedTuple):
    long_name: str  # LOINC's own
    names: tuple[str, ...]  # as reports print it, keyed by `normalize.analyte_key` and with no "%"
    note: str = ""


_MORPHOLOGY_NOTE = ("LOINC has one code for normal forms and none for the criteria used. Strict (Kruger) and older criteria count differently, so "
                    "give this code to names of one kind only.")
_DNA_NOTE = "This code is for flow cytometry only. Leave the test without a code if the report names another method."

CODES: dict[str, Code] = {
    "3160-9": Code("Volume of Semen", ("volume", "semen volume", "ejaculate volume", "volume of semen", "volume of ejaculate", "specimen volume",
                                       "sample volume")),
    "9780-8": Code("Spermatozoa [#/volume] in Semen", ("concentration", "sperm concentration", "sperm density", "spermatozoa concentration",
                                                       "sperm conc", "sperm count", "count")),
    "107184-4": Code("Spermatozoa [#] in Semen", ("total sperm count", "total sperm number", "total sperm", "sperm count total", "sperm total count",
                                                  "total sperm count per ejaculate", "total count", "sperm count", "count")),
    "6800-7": Code("Spermatozoa Motile/Spermatozoa in Semen", ("motility", "total motility", "motility total", "sperm motility", "total sperm motility",
                                                               "sperm motility total", "motile", "motile sperm", "total motile sperm")),
    "14194-5": Code("Spermatozoa Progressive/Spermatozoa in Semen", (
        "progressive motility", "sperm progressive motility", "progressive sperm motility", "motility progressive", "progressive", "progressive motility pr",
        "progressive motile sperm")),
    "10620-3": Code("Spermatozoa Nonprogressive/Spermatozoa in Semen", (
        "non progressive motility", "nonprogressive motility", "motility non progressive", "motility nonprogressive", "non progressive", "nonprogressive",
        "non progressive motility np", "sperm non progressive motility")),
    "10611-2": Code("Spermatozoa Immotile/Spermatozoa in Semen", ("immotile", "immotile sperm", "immotile spermatozoa", "sperm immotile", "immotility",
                                                                  "immotile im")),
    "10622-9": Code("Spermatozoa Normal/Spermatozoa in Semen", (
        "morphology", "normal morphology", "morphology normal", "normal forms", "sperm morphology", "normal sperm morphology", "sperm morphology normal",
        "strict morphology", "morphology strict", "morphology strict criteria", "sperm morphology strict", "kruger morphology", "morphology kruger",
        "normal forms strict"), _MORPHOLOGY_NOTE),
    "10613-8": Code("Spermatozoa Viable/Spermatozoa in Semen", ("vitality", "viability", "sperm vitality", "sperm viability", "viable", "viable sperm",
                                                                "live sperm")),
    "2752-4": Code("pH of Semen", ("ph", "semen ph", "ph semen")),
    "10580-9": Code("Liquefaction [Time] in Semen", ("liquefaction", "liquefaction time", "semen liquefaction time")),
    "10579-1": Code("Leukocytes [#/volume] in Semen", ("wbc", "wbcs", "leukocytes", "leucocytes", "white blood cells", "semen wbc", "semen leukocytes",
                                                       "leukocyte concentration")),
    "10585-8": Code("Round cells [#/volume] in Semen", ("round cells", "round cell concentration", "semen round cells")),
    "104620-0": Code("DNA fragmentation index in Semen by Flow cytometry (FC)", (
        "dna fragmentation index", "dna fragmentation index dfi", "dfi", "sperm dna fragmentation index", "sperm dna fragmentation", "dna fragmentation"), _DNA_NOTE),
    "107482-2": Code("Spermatozoa Motile [#] in Semen", ("total motile count", "total motile sperm count", "total motile sperm", "total motile sperm number",
                                                         "tmc", "tmsc")),
}
# Not one code's sign of a semen analysis: a culture or a DNA test of semen can print these too.
_ANY_SEMEN_TEST = {"3160-9", "2752-4", "10580-9", "10579-1", "10585-8", "104620-0"}
_ANALYSIS = CODES.keys() - _ANY_SEMEN_TEST
_SAYS_SEMEN = {"sperm", "spermatozoa", "semen", "ejaculate"}


def name_key(name: str | None) -> str:
    """A printed name as the suggestions key it: `analyte_key` with no "%" or "percent"."""
    return " ".join(w for w in normalize.analyte_key(name).replace("%", " ").split() if w != "percent")


def _named(name: str | None, specimen: str | None) -> list[str]:
    """The codes a printed name can stand for on a result of this specimen, before its unit is looked at."""
    key, held = name_key(name), normalize.specimen_key(specimen)
    if held != SPECIMEN and (held or not _SAYS_SEMEN & set(key.split())):
        return []
    return [code for code, c in CODES.items() if key in c.names]


def suggest(name: str | None, specimens: Iterable[str | None], units: Iterable[str | None], *, any_specimen: bool) -> dict | None:
    """The one code that fits a test name's rows, from the specimens they record and the units of those with a number.

    `any_specimen`: the code would be saved for the name whatever the specimen, so the name itself has to say semen, even
    when every row so far is semen: a later urine "Volume" would take the code too."""
    units, codes = list(units), set(CODES)
    for sp in {*specimens, *([None] if any_specimen else [])}:
        codes &= set(_named(name, sp))
    fits = [c for c in codes if units and all(normalize.factor(c, u) for u in units)]
    return {"loinc": fits[0], "long_name": CODES[fits[0]].long_name, "note": CODES[fits[0]].note} if len(fits) == 1 else None


def is_analysis(loinc: str | None, name: str | None, specimen: str | None) -> bool:
    """Whether a result shows its report is a semen analysis: a sperm count, motility, morphology or vitality, or any
    other line about sperm in semen ("Sperm, post-vasectomy"), but not a DNA or antibody test alone."""
    if loinc in _ANALYSIS or _ANALYSIS & set(_named(name, specimen)):
        return True
    words = set(name_key(name).split())
    return normalize.specimen_key(specimen) == SPECIMEN and bool(words & {"sperm", "spermatozoa"}) and not words & {"dna", "antibody", "antibodies"}
