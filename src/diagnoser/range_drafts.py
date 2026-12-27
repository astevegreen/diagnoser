"""Drafted set ranges: the starter table the owner accepts ranges from (PLAN §6.5; owner, 8 Dec 2026).

Each `Draft` is one range as an official US guideline body or US lab-standards body states it: the numbers and
the bound rule, and the citation (body, document, year, URL, locator), never the guideline's text. A draft does
nothing until the owner accepts it on the page for a profile; the accepted range is copied into an event, so a
later edit here never changes it silently. The table is a Python tuple, as `normalize.UNITS` is, because the
pre-commit guard blocks `.csv`, `.tsv` and `.jsonl`.

**Which ranges, their numbers and their conditions are medical.** An agent drafted them from public sources (M4,
10 Dec 2026), reviewed in a pull request: one row or more for every code in `normalize.UNITS`, never a list
tailored to anyone's records. A number appears only where the cited page itself states it; a test for which no US
body publishes one population interval is `lab_established` (CLSI EP28) and the assay-dependent enzymes are
`method_dependent`, both with no numbers, so the lab's printed range stands. A condition appears only where the
source states it. The rows were drafted while the pregnancy and menopause vocabularies were empty, so a row the
source gives for pregnancy is left out and a row for people who aren't pregnant says so in its note; the vocabularies
exist since 26 Dec 2026, and redrafting those rows is its own step (docs/follow-ups.md, "Pregnancy rows"), since a
changed note changes the draft's hash. A draft can't be made without its source,
in its test's standard unit, with its conditions in the owner's vocabularies (`set_ranges`). `NAMES` gives each code
a plain name for the page, apart from the drafts, so renaming a test never changes a draft's hash.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import re
from dataclasses import dataclass

from diagnoser import normalize, set_ranges

_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


@dataclass(frozen=True)
class Draft:
    draft_id: str  # stable, "rd-<loinc>-<slug>"; re-accepting the same id replaces
    loinc: str
    unit: str  # must equal normalize.UNITS[loinc][0]
    low: float | None
    high: float | None
    low_inclusive: bool = True
    high_inclusive: bool = True  # as the source states it ("<100" -> 100, False)
    kind: str = "reference"  # one of set_ranges.KINDS
    age_min: int | None = None  # completed years, inclusive
    age_max: int | None = None  # completed years, exclusive (40-49 == 40..50)
    sex: str | None = None  # "female" | "male" | None (any)
    pregnancy: str | None = None  # from set_ranges.PREGNANCY_VALUES (the owner's vocabulary)
    menopause: str | None = None  # from set_ranges.MENOPAUSE_VALUES (the owner's vocabulary)
    fasting: bool | None = None
    region: str = "US"
    body: str = ""  # the guideline or standards body
    document: str = ""
    source_year: int = 0
    source_url: str = ""
    locator: str = ""  # table / section / recommendation number
    note: str = ""

    def __post_init__(self) -> None:
        if not normalize.loinc_ok(self.loinc) or self.loinc not in normalize.UNITS:
            raise ValueError("a draft needs a well-formed LOINC code that the unit table knows")
        if self.unit != normalize.UNITS[self.loinc][0]:
            raise ValueError("a draft's unit must be its test's standard unit in the unit table")
        prefix = f"rd-{self.loinc}-"
        if not (isinstance(self.draft_id, str) and self.draft_id.startswith(prefix) and _SLUG.fullmatch(self.draft_id[len(prefix):])):
            raise ValueError("a draft's id is rd-<loinc>-<slug>")
        if not (_text(self.body) and _text(self.document) and _count(self.source_year) and self.source_year > 0):
            raise ValueError("a draft needs its source: the body, the document and the year")
        if self.kind not in set_ranges.KINDS:
            raise ValueError(f"a draft's kind is one of {', '.join(set_ranges.KINDS)}")
        if any(b is not None and not _number(b) for b in (self.low, self.high)):
            raise ValueError("a draft's bounds are numbers")
        if not (isinstance(self.low_inclusive, bool) and isinstance(self.high_inclusive, bool)):
            raise ValueError("a draft's bound rules are true or false")
        numbers = self.low is not None or self.high is not None
        if self.kind in set_ranges.NUMBERLESS_KINDS and numbers:
            raise ValueError(f"a {self.kind} draft carries no numbers")
        if self.kind not in set_ranges.NUMBERLESS_KINDS and not numbers:
            raise ValueError(f"a {self.kind} draft needs a low or a high")
        if self.low is not None and self.high is not None and (
            self.low > self.high or (self.low == self.high and not (self.low_inclusive and self.high_inclusive))
        ):
            raise ValueError("a draft's low must be below its high")
        if any(a is not None and not (_count(a) and a >= 0) for a in (self.age_min, self.age_max)):
            raise ValueError("a draft's ages are whole years")
        if self.age_min is not None and self.age_max is not None and self.age_min >= self.age_max:
            raise ValueError("a draft's age band must end after it starts")
        if self.sex is not None and self.sex not in set_ranges.SEXES:
            raise ValueError(f"a draft's sex is one of {', '.join(set_ranges.SEXES)}, or none for any")
        if self.pregnancy is not None and self.pregnancy not in set_ranges.PREGNANCY_VALUES:
            raise ValueError("a draft's pregnancy value must come from the owner's vocabulary")
        if self.menopause is not None and self.menopause not in set_ranges.MENOPAUSE_VALUES:
            raise ValueError("a draft's menopause value must come from the owner's vocabulary")
        if self.pregnancy in set_ranges.UNSURE or self.menopause in set_ranges.UNSURE:
            raise ValueError("a draft can't be conditioned on not being sure")
        if self.sex == "male" and (self.pregnancy is not None or self.menopause is not None):
            raise ValueError(f"a male draft can't be conditioned on {' or '.join(set_ranges.FEMALE_ONLY)}")
        if self.fasting is not None and not isinstance(self.fasting, bool):
            raise ValueError("a draft's fasting condition is true, false or none")


def _text(x: object) -> bool:
    return isinstance(x, str) and bool(x.strip())


def _count(x: object) -> bool:
    return isinstance(x, int) and not isinstance(x, bool)


def _number(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


# ---- the table --------------------------------------------------------------------------------------------------
# Each source below is the page the numbers were read from (Dec 2026). A note gives the numbers and context in the
# drafter's own words, never the source's text; the owner's open questions are in docs/follow-ups.md.

_ADA = {"body": "ADA", "document": "Standards of Care in Diabetes 2026, section 2: Diagnosis and Classification of Diabetes",
        "source_year": 2026, "source_url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC12690183", "locator": "Table 2.1 and Table 2.2"}
_ACC_AHA = {"body": "ACC/AHA", "document": "AHA news release on the 2026 Guideline on the Management of Dyslipidemia",
            "source_year": 2026,
            "source_url": "https://newsroom.heart.org/news/accaha-issue-updated-guideline-for-managing-lipids-cholesterol",
            "locator": "the release's LDL cholesterol goals"}
_NHLBI = {"body": "NHLBI (NIH)", "document": "Blood Cholesterol: Diagnosis", "source_year": 2024,
          "source_url": "https://www.nhlbi.nih.gov/health/blood-cholesterol/diagnosis", "locator": "Lipoprotein (lipid) panel"}
_ATP3 = {"body": "NCEP (NHLBI)", "document": "ATP III Guidelines At-A-Glance Quick Desk Reference (NIH Publication 01-3305)",
         "source_year": 2001, "source_url": "https://www.nhlbi.nih.gov/files/docs/guidelines/atglance.pdf"}
_CDC = {"body": "CDC", "document": "Recommendations to Prevent and Control Iron Deficiency in the United States (MMWR 47, RR-3)",
        "source_year": 1998, "source_url": "https://www.cdc.gov/mmwr/preview/mmwrhtml/00051880.htm", "locator": "Table 6"}
_NKF = {"body": "NKF", "document": "Estimated Glomerular Filtration Rate (eGFR)", "source_year": 2026,
        "source_url": "https://www.kidney.org/kidney-topics/estimated-glomerular-filtration-rate-egfr",
        "locator": "what the results mean, and the table of stages"}
_AHA_CRP = {"body": "AHA", "document": "hsCRP: Toolkit for Professionals", "source_year": 2026,
            "source_url": "https://professional.heart.org/en/-/media/PHD-Files/Education/hsCRP-Toolkit-for-Professionals.pdf",
            "locator": "page 2, hsCRP ranges"}
_IOM = {"body": "IOM (now NAM)",
        "document": "The 2011 Report on Dietary Reference Intakes for Calcium and Vitamin D: the committee's summary (JCEM 96:53)",
        "source_year": 2011, "source_url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC3046611",
        "locator": "Serum 25OHD levels and screening"}
_ACG = {"body": "ACG", "document": "ACG Clinical Guideline: Evaluation of Abnormal Liver Chemistries", "source_year": 2017,
        "source_url": "https://doi.org/10.1038/ajg.2016.517",
        "locator": "What are truly normal liver chemistry tests? (summary statements)"}
_CLSI = {"body": "CLSI",
         "document": "EP28-A3c: Defining, Establishing, and Verifying Reference Intervals in the Clinical Laboratory",
         "source_year": 2010, "source_url": "https://clsi.org/shop/standards/ep28/", "locator": "the standard as a whole"}

_LAB = ("No US guideline or lab-standards body publishes one population interval for this test that could be checked; "
        "each lab establishes or verifies its own (CLSI EP28), so the lab's printed range stands.")
_NOT_PREGNANT = "For people who aren't pregnant; the pregnancy vocabulary is empty, so the row carries no pregnancy condition."
_LDL = ("The goal for preventing a first event at borderline or intermediate risk. The release gives lower goals at high "
        "risk (below 70) and for very high risk with ASCVD (below 55); which one applies depends on a risk category the "
        "app doesn't hold. The guideline's full text couldn't be opened for this draft, so the numbers "
        "are the AHA release's.")
_ATP3_NOTE = "ATP III covers adults 20 and over. NHLBI's ATP III page points to the newer 2013 ACC/AHA guideline."
_ANEMIA = ("CDC's anemia cutoff: a value below it counts as anemia. CDC raises its cutoffs for smokers and at altitude "
           "(Table 7), which the app doesn't hold.")
_NOT_PREGNANT_CDC = (" For females who aren't pregnant, lactating women included; CDC's values by week or trimester of "
                     "pregnancy are left out because the pregnancy vocabulary is empty.")
_INFANTS = " CDC also uses this row for infants 6 to 12 months old."
_EGFR = ("NKF: 90 or more is in the normal range; 60 to 89 may mean early kidney disease, 15 to 59 kidney disease and "
         "below 15 kidney failure. NKF notes that eGFR falls with age. The page doesn't tell the equations apart; the "
         "row is drafted for the CKD-EPI codes only.")
_MDRD = ("This code is eGFR by the older MDRD equation. NKF's 90 or more isn't drafted for it: NKF's page doesn't tell the "
         "equations apart, and labs often print an MDRD result above 60 as \"> 60\", which can't be judged against 90. So "
         "the lab's printed range stands (the owner's choice, 21 Dec 2026).")
_SEMEN = "No range is drafted for the semen analysis tests, so the lab's printed range stands (each lab establishes or verifies its own, CLSI EP28)."
_NOT_DRAFTED = ("No range is drafted for this test yet, so the lab's printed range stands (each lab establishes or verifies its own, CLSI EP28). "
                "Any guideline cutoff would be the owner's to choose.")
_LIVER = "ACG (2017): the upper limits for AST and ALT vary between labs."


def _row(loinc: str, slug: str, source: dict, *, kind: str, low: float | None = None, high: float | None = None,
         **rest) -> Draft:
    return Draft(draft_id=f"rd-{loinc}-{slug}", loinc=loinc, unit=normalize.UNITS[loinc][0], low=low, high=high,
                 kind=kind, **(source | rest))


def _lab(loinc: str, note: str = _LAB) -> Draft:
    return _row(loinc, "clsi-ep28", _CLSI, kind="lab_established", note=note)


def _anemia(loinc: str, cutoffs: tuple[float, ...]) -> tuple[Draft, ...]:
    """CDC Table 6's ten bands for people who aren't pregnant, in its order: children 1-<2, 2-<5, 5-<8, 8-<12 (any
    sex), then men and then women 12-<15, 15-<18, 18 and over. A value at the cutoff is not anemia."""
    bands = [(None, 1, 2), (None, 2, 5), (None, 5, 8), (None, 8, 12)] + [
        (sex, lo, hi) for sex in ("male", "female") for lo, hi in ((12, 15), (15, 18), (18, None))]
    out = []
    for (sex, lo, hi), cutoff in zip(bands, cutoffs, strict=True):
        slug = f"cdc-1998-{sex or 'age'}-{lo}-{hi if hi is not None else 'up'}"
        note = _ANEMIA + (_INFANTS if lo == 1 else "") + (_NOT_PREGNANT_CDC if sex == "female" else "")
        out.append(_row(loinc, slug, _CDC, kind="decision_limit", low=cutoff, low_inclusive=True, age_min=lo, age_max=hi,
                        sex=sex, note=note))
    return tuple(out)


DRAFTS: tuple[Draft, ...] = (
    # Diabetes (ADA): below the prediabetes ranges, for people who aren't pregnant.
    _row("4548-4", "ada-2026", _ADA, kind="decision_limit", high=5.7, high_inclusive=False,
         note="Below the ADA's prediabetes range (5.7 to 6.4%); 6.5% or more meets the diabetes criterion. " + _NOT_PREGNANT),
    # One row for both glucose codes: 1558-6 says fasting itself (`set_ranges.FASTING_LOINCS`), 2345-7 needs the mark.
    *(_row(code, "ada-2026-fasting", _ADA, kind="decision_limit", high=100.0, high_inclusive=False, fasting=True,
           note="Fasting plasma glucose below the ADA's impaired fasting glucose range (100 to 125 mg/dL); 126 or more "
                "meets the diabetes criterion. ADA counts as fasting nothing with calories for at least 8 hours. " + _NOT_PREGNANT)
      for code in ("2345-7", "1558-6")),
    # Lipids.
    _row("13457-7", "acc-aha-2026", _ACC_AHA, kind="risk_target", high=100.0, high_inclusive=False, note=_LDL),
    _row("18262-6", "acc-aha-2026", _ACC_AHA, kind="risk_target", high=100.0, high_inclusive=False, note=_LDL),
    _row("43396-1", "nhlbi-2024", _NHLBI, kind="risk_target", high=130.0, high_inclusive=False,
         note="NHLBI's goal for a healthy lipid profile; NHLBI says a provider may ask for a fast before the panel, so "
              "the row carries no fasting condition. The 2026 ACC/AHA guideline sets lower non-HDL goals with ASCVD "
              "(below 100) and at very high risk (below 85), as ACC's Cardiology Magazine gives them (\"Getting to "
              "Goals\", September 2026); which one applies depends on a risk category the app doesn't hold."),
    _row("2085-9", "nhlbi-2024-male", _NHLBI, kind="risk_target", low=40.0, low_inclusive=True, sex="male",
         note="NHLBI's goal for a healthy lipid profile: at least 40 mg/dL for men, 50 for women. ATP III (2001) "
              "classed below 40 as low for anyone."),
    _row("2085-9", "nhlbi-2024-female", _NHLBI, kind="risk_target", low=50.0, low_inclusive=True, sex="female",
         note="NHLBI's goal for a healthy lipid profile: at least 50 mg/dL for women, 40 for men. ATP III (2001) "
              "classed below 40 as low for anyone."),
    _row("2093-3", "ncep-atp3-2001-adult", _ATP3, kind="decision_limit", high=200.0, high_inclusive=False, age_min=20,
         locator="Step 1, classification of total cholesterol",
         note="ATP III's desirable class; 200 to 239 is borderline high and 240 or more high. ATP III takes total "
              "cholesterol from a nonfasting sample too, so the row carries no fasting condition. " + _ATP3_NOTE),
    _row("2571-8", "ncep-atp3-2001-adult-fasting", _ATP3, kind="decision_limit", high=150.0, high_inclusive=False,
         age_min=20, fasting=True, locator="Step 9, classification of serum triglycerides (the fast: Step 1)",
         note="ATP III's normal class; 150 to 199 is borderline high, 200 to 499 high and 500 or more very high, "
              "measured after a 9 to 12 hour fast. " + _ATP3_NOTE),
    _lab("13458-5"),
    # Blood count: CDC's anemia cutoffs for hemoglobin and hematocrit; each lab's own interval for the rest.
    *_anemia("718-7", (11.0, 11.1, 11.5, 11.9, 12.5, 13.3, 13.5, 11.8, 12.0, 12.0)),
    *_anemia("4544-3", (32.9, 33.0, 34.5, 35.4, 37.3, 39.7, 39.9, 35.7, 35.9, 35.7)),
    *(_lab(code) for code in ("6690-2", "789-8", "787-2", "785-6", "786-4", "788-0", "777-3", "751-8", "731-0", "742-7",
                              "711-2", "704-7", "770-8", "736-9", "5905-5", "713-8", "706-2")),
    # Kidney.
    *(_row(code, "nkf-2026", _NKF, kind="decision_limit", low=90.0, low_inclusive=True, note=_EGFR)
      for code in ("98979-8", "62238-1")),
    # MDRD: no numbers since 21 Dec 2026. The ids stay the ones first drafted, so a range accepted from the earlier draft
    # reads "the draft has changed since", keeps its numbers, and is replaced (not refused as an overlap) on re-accepting.
    *(_row(code, "nkf-2026", _CLSI, kind="lab_established", note=_MDRD) for code in ("33914-3", "48642-3", "48643-1")),
    _lab("3094-0"),
    _lab("2160-0"),
    # Electrolytes and proteins.
    *(_lab(code) for code in ("2951-2", "2823-3", "2075-0", "2028-9", "1963-8", "17861-6", "2885-2", "1751-7", "10834-0",
                              "1759-0")),
    # Liver: the enzymes depend on the assay; bilirubin is the lab's.
    _row("1742-6", "acg-2017", _ACG, kind="method_dependent",
         note="ACG (2017): the upper limits for AST and ALT vary between labs. It names a healthy upper limit for ALT of "
              "29 to 33 IU/L in men and 19 to 25 IU/L in women; the row carries no numbers, as the plan sets for these "
              "enzymes."),
    _row("1920-8", "acg-2017", _ACG, kind="method_dependent", note=_LIVER),
    _row("6768-6", "acg-2017", _ACG, kind="method_dependent",
         note="ACG (2017) suggests relying on the lab's own upper limit for alkaline phosphatase."),
    _lab("1975-2", _LAB + " ACG (2017) suggests relying on the lab's own upper limit for bilirubin."),
    # Thyroid.
    *(_lab(code) for code in ("3016-3", "3024-7", "3051-0", "3026-2", "3053-6")),
    # Iron.
    _lab("2498-4"),
    _lab("2500-7"),
    _lab("2276-4", _LAB + " CDC (1998) takes 15 ng/mL (ug/L) or less as confirming iron deficiency in women of childbearing "
                          "age who have anemia, and in children whose anemia doesn't respond to iron; that needs a condition "
                          "the app doesn't hold, so no number is drafted."),
    _lab("2502-3", _LAB + " CDC (1998) says below 16% is often used in adults to confirm iron deficiency, alongside other "
                          "tests; it isn't stated as a population interval, so no number is drafted."),
    # Vitamins.
    _row("62292-8", "iom-2011", _IOM, kind="decision_limit", low=20.0, low_inclusive=True, high=50.0, high_inclusive=True,
         note="IOM: 20 ng/mL (50 nmol/L) meets the needs of at least 97.5% of people and 16 ng/mL those of about half; "
              "above 50 ng/mL (125 nmol/L) raises concern."),
    _lab("1989-3", _LAB + " IOM's 25-hydroxyvitamin D numbers are for the total of D2 and D3 (code 62292-8); this code "
                          "measures D3 alone, so no number is drafted."),
    _lab("2132-9"),
    _lab("2284-8"),
    # Other chemistry.
    _lab("19123-9"),
    _lab("2777-1"),
    _lab("3084-1"),
    _lab("20448-7"),
    # Inflammation.
    _row("30522-7", "aha-2026", _AHA_CRP, kind="decision_limit", high=3.0, high_inclusive=True,
         note="AHA's relative risk categories: below 1.0 lower, 1.0 to 3.0 average, above 3.0 higher; the row takes the "
              "top of the average band. The 2026 dyslipidemia guideline, as the toolkit gives it, counts 2.0 or more on "
              "two occasions as a risk enhancer at borderline risk."),
    _lab("1988-5", _LAB + " AHA's risk categories are for high-sensitivity CRP (code 30522-7); this code is the "
                          "standard assay, so no number is drafted."),
    _lab("30341-2"),
    _lab("4537-7"),
    # Semen analysis: no numbers.
    *(_lab(code, _SEMEN) for code in ("3160-9", "9780-8", "107184-4", "6800-7", "14194-5", "10620-3", "10611-2", "10622-9", "10613-8", "2752-4",
                                      "10580-9", "10579-1", "10585-8", "104620-0", "107482-2")),
    # Hormones, heart risk, urine, clotting, stool and other tests (23 Dec 2026): no numbers.
    *(_lab(code, _NOT_DRAFTED) for code in (
        "2986-8", "2991-8", "2990-0", "13967-5", "2243-4", "2839-9", "15067-2", "10501-5", "2842-3", "38476-8", "2143-6", "2191-5",
        "1668-3", "2731-8", "1884-6", "1869-7", "10835-7", "43583-4", "13965-9", "33863-2", "3097-3", "9318-7", "14959-1", "1754-1",
        "14957-5", "2161-8", "2888-6", "2890-2", "2889-4", "2965-2", "5811-5", "2756-5", "5803-2", "2857-1", "10886-0", "12841-3",
        "2324-2", "2157-6", "2532-0", "3040-3", "1798-8", "1968-7", "5902-2", "6301-6", "14979-9", "3173-2", "3255-7", "48065-7",
        "48066-5", "38445-3", "25907-7",
        # Heart muscle and strain, thyroid and other antibodies, total IgE.
        "10839-9", "6598-7", "89579-7", "67151-1", "30934-4", "33762-6", "8099-4", "8098-6", "5385-0", "30166-3", "29953-7", "11572-5",
        "53027-9", "33935-8", "5130-0", "33800-4", "31017-7", "19113-0",
        # Reticulocytes, blood proteins, ammonia, tumor markers, drug levels, IgE to one allergen.
        "17849-1", "4679-7", "60474-4", "14196-0", "4542-7", "2064-4", "2465-3", "2458-8", "2472-9", "4485-9", "4498-2", "16362-6",
        "2039-6", "1834-1", "53962-7", "10334-1", "24108-3", "6875-9", "17842-6", "11253-2", "77348-1", "3520-4", "53828-0", "20578-1",
        "4092-3", "4090-7", "4091-5", "14334-7", "10535-3", "4086-5", "3968-5", "3432-2", "6206-7", "6106-9", "7258-7", "6276-0",
        "6248-9", "6242-2", "6246-3", "6082-2", "6273-7", "6136-6", "6019-4", "6718-1", "6833-8", "6098-8", "6096-2", "6095-4",
        "6265-3", "6085-5", "15283-5", "6020-2",
    )),
)

NAMES: dict[str, str] = {  # a plain name per code for the page, where the records print none; not part of a draft
    "4548-4": "Hemoglobin A1c", "13457-7": "LDL cholesterol (calculated)", "3016-3": "TSH",
    "1988-5": "C-reactive protein", "6690-2": "White blood cells", "789-8": "Red blood cells", "718-7": "Hemoglobin",
    "4544-3": "Hematocrit", "787-2": "MCV", "785-6": "MCH", "786-4": "MCHC", "788-0": "RDW", "777-3": "Platelets",
    "751-8": "Neutrophils, absolute", "731-0": "Lymphocytes, absolute", "742-7": "Monocytes, absolute",
    "711-2": "Eosinophils, absolute", "704-7": "Basophils, absolute", "770-8": "Neutrophils, %",
    "736-9": "Lymphocytes, %", "5905-5": "Monocytes, %", "713-8": "Eosinophils, %", "706-2": "Basophils, %",
    "2345-7": "Glucose", "1558-6": "Glucose, fasting", "3094-0": "Urea nitrogen (BUN)", "2160-0": "Creatinine", "98979-8": "eGFR (CKD-EPI 2021)",
    "62238-1": "eGFR (CKD-EPI 2009)", "33914-3": "eGFR (MDRD)", "48642-3": "eGFR (MDRD, race-split code)",
    "48643-1": "eGFR (MDRD, race-split code)", "2951-2": "Sodium", "2823-3": "Potassium", "2075-0": "Chloride",
    "2028-9": "Carbon dioxide, total", "1963-8": "Bicarbonate", "17861-6": "Calcium", "2885-2": "Protein, total",
    "1751-7": "Albumin", "10834-0": "Globulin", "1759-0": "Albumin/globulin ratio", "1975-2": "Bilirubin, total",
    "6768-6": "Alkaline phosphatase", "1920-8": "AST", "1742-6": "ALT", "2093-3": "Cholesterol, total",
    "2085-9": "HDL cholesterol", "43396-1": "Non-HDL cholesterol", "13458-5": "VLDL cholesterol",
    "18262-6": "LDL cholesterol (direct)", "2571-8": "Triglycerides", "3024-7": "Free T4", "3051-0": "Free T3",
    "3026-2": "T4, total", "3053-6": "T3, total", "2498-4": "Iron", "2500-7": "Iron binding capacity (TIBC)",
    "2276-4": "Ferritin", "2502-3": "Iron saturation", "62292-8": "25-hydroxyvitamin D (D2 + D3)",
    "1989-3": "25-hydroxyvitamin D3", "2132-9": "Vitamin B12", "2284-8": "Folate", "19123-9": "Magnesium",
    "2777-1": "Phosphate", "3084-1": "Urate", "20448-7": "Insulin", "30522-7": "C-reactive protein (high sensitivity)",
    "30341-2": "ESR", "4537-7": "ESR (Westergren)",
    "3160-9": "Semen volume", "9780-8": "Sperm concentration", "107184-4": "Sperm count, total", "6800-7": "Sperm motility, total",
    "14194-5": "Sperm motility, progressive", "10620-3": "Sperm motility, non-progressive", "10611-2": "Sperm, immotile",
    "10622-9": "Sperm morphology, normal forms", "10613-8": "Sperm vitality", "2752-4": "Semen pH", "10580-9": "Semen liquefaction time",
    "10579-1": "Semen white blood cells", "10585-8": "Semen round cells", "104620-0": "Sperm DNA fragmentation index",
    "107482-2": "Motile sperm count, total",
    "2986-8": "Testosterone, total", "2991-8": "Testosterone, free", "2990-0": "Testosterone, bioavailable",
    "13967-5": "Sex hormone binding globulin (SHBG)", "2243-4": "Estradiol", "2839-9": "Progesterone", "15067-2": "FSH", "10501-5": "LH",
    "2842-3": "Prolactin", "38476-8": "Anti-Mullerian hormone (AMH)", "2143-6": "Cortisol", "2191-5": "DHEA sulfate",
    "1668-3": "17-hydroxyprogesterone", "2731-8": "Parathyroid hormone (PTH), intact", "1884-6": "Apolipoprotein B",
    "1869-7": "Apolipoprotein A-I", "10835-7": "Lipoprotein(a), mass", "43583-4": "Lipoprotein(a), molar", "13965-9": "Homocysteine",
    "33863-2": "Cystatin C", "3097-3": "BUN/creatinine ratio", "9318-7": "Urine albumin/creatinine ratio",
    "14959-1": "Urine microalbumin/creatinine ratio", "1754-1": "Urine albumin", "14957-5": "Urine microalbumin",
    "2161-8": "Urine creatinine", "2888-6": "Urine protein", "2890-2": "Urine protein/creatinine ratio",
    "2889-4": "Urine protein, 24 hours", "2965-2": "Urine specific gravity", "5811-5": "Urine specific gravity (test strip)",
    "2756-5": "Urine pH", "5803-2": "Urine pH (test strip)", "2857-1": "PSA, total", "10886-0": "PSA, free", "12841-3": "PSA, free %",
    "2324-2": "GGT", "2157-6": "Creatine kinase", "2532-0": "Lactate dehydrogenase", "3040-3": "Lipase", "1798-8": "Amylase",
    "1968-7": "Bilirubin, direct", "5902-2": "Prothrombin time", "6301-6": "INR", "14979-9": "aPTT", "3173-2": "aPTT (blood)",
    "3255-7": "Fibrinogen", "48065-7": "D-dimer (FEU)", "48066-5": "D-dimer (DDU)", "38445-3": "Stool calprotectin",
    "25907-7": "Stool pancreatic elastase",
    "10839-9": "Troponin I", "6598-7": "Troponin T", "89579-7": "Troponin I, high-sensitivity", "67151-1": "Troponin T, high-sensitivity",
    "30934-4": "BNP", "33762-6": "NT-proBNP", "8099-4": "Thyroid peroxidase (TPO) antibody", "8098-6": "Thyroglobulin antibody",
    "5385-0": "TSH receptor antibody (TRAb)", "30166-3": "Thyroid stimulating immunoglobulin (TSI)", "29953-7": "ANA titer",
    "11572-5": "Rheumatoid factor", "53027-9": "Anti-CCP antibody", "33935-8": "Anti-CCP antibody, IgG", "5130-0": "Anti-dsDNA antibody",
    "33800-4": "Anti-dsDNA antibody, IgG", "31017-7": "Tissue transglutaminase antibody, IgA", "19113-0": "IgE, total",
    "17849-1": "Reticulocytes, % (automated)", "4679-7": "Reticulocytes, %", "60474-4": "Reticulocytes, absolute (automated)",
    "14196-0": "Reticulocytes, absolute", "4542-7": "Haptoglobin", "2064-4": "Ceruloplasmin", "2465-3": "IgG, total", "2458-8": "IgA, total",
    "2472-9": "IgM, total", "4485-9": "Complement C3", "4498-2": "Complement C4", "16362-6": "Ammonia", "2039-6": "CEA", "1834-1": "AFP",
    "53962-7": "AFP (tumor marker)", "10334-1": "CA 125", "24108-3": "Sialyl Lewis A (CA 19-9)", "6875-9": "MUC1 antigen (CA 15-3)", "17842-6": "MUC1 antigen (CA 27.29)",
    "11253-2": "Tacrolimus level", "77348-1": "Tacrolimus level, trough", "3520-4": "Cyclosporine level", "53828-0": "Cyclosporine level, trough",
    "20578-1": "Vancomycin level", "4092-3": "Vancomycin level, trough", "4090-7": "Vancomycin level, peak", "4091-5": "Vancomycin level, random",
    "14334-7": "Lithium level", "10535-3": "Digoxin level", "4086-5": "Valproate level", "3968-5": "Phenytoin level", "3432-2": "Carbamazepine level",
    "6206-7": "Peanut IgE", "6106-9": "Egg white IgE", "7258-7": "Cow milk IgE", "6276-0": "Wheat IgE", "6248-9": "Soybean IgE", "6242-2": "Sesame IgE",
    "6246-3": "Shrimp IgE", "6082-2": "Codfish IgE", "6273-7": "Walnut IgE", "6136-6": "Hazelnut IgE", "6019-4": "Almond IgE", "6718-1": "Cashew IgE",
    "6833-8": "Cat dander IgE", "6098-8": "Dog dander IgE", "6096-2": "Dust mite IgE (D. pteronyssinus)", "6095-4": "Dust mite IgE (D. farinae)",
    "6265-3": "Timothy grass IgE", "6085-5": "Common ragweed IgE", "15283-5": "Silver birch IgE", "6020-2": "Alternaria IgE",
}

CHANGEABLE = ("low", "high", "low_inclusive", "high_inclusive")  # what the owner may change as a draft is accepted


def draft_hash(draft: Draft) -> str:
    """A short hash of every field of the draft. The accepted range's event keeps it, so the page can say the draft
    changed since."""
    body = json.dumps(dataclasses.asdict(draft), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def accepted(draft: Draft, **changes: float | bool | None) -> dict:
    """The range `set_ranges.accept` records for a draft: as written, or with the owner's numbers and bound rules
    (`CHANGEABLE`). It keeps the draft's id, conditions and citation, the draft's hash, and whether the owner changed
    it, so it is labelled "changed by you"."""
    if set(changes) - set(CHANGEABLE):
        raise ValueError(f"only a draft's {', '.join(CHANGEABLE)} can be changed as it is accepted")
    values = {k: changes.get(k, getattr(draft, k)) for k in CHANGEABLE}
    return {
        "range_id": draft.draft_id, "based_on": draft.draft_id, "draft_hash": draft_hash(draft),
        "loinc": draft.loinc, "unit": draft.unit, **values, "kind": draft.kind,
        "conditions": {k: getattr(draft, k) for k in set_ranges.CONDITION_KEYS},
        "body": draft.body, "document": draft.document, "source_year": draft.source_year, "source_url": draft.source_url,
        "changed": any(values[k] != getattr(draft, k) for k in CHANGEABLE),
    }
