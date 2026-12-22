"""Drafted panels: which tests a panel's name stands for, for the owner to accept (owner, 21 Dec 2026).

A follow-up often names a panel ("repeat the lipid panel"), and a report prints the panel's tests, never its name.
Each `Draft` lists a panel's tests, the names people use for the panel in a note, and its sources. **A draft does
nothing until the owner accepts it on the page** (`/panels`); the accepted panel is copied into an event
(`panels.py`), so a later edit here never changes it silently.

**Which tests a panel covers is medical.** An agent drafted these from public sources, read 21 Dec 2026:

- **Codes:** each was looked up by its meaning on the NLM Clinical Table Search Service, which serves LOINC's own
  data. A test has several codes where labs report it under several (another method, whole blood instead of serum).
- **Printed names:** only those seen on a lab's or MedlinePlus' page or in the CMS table. They count a result that
  has no code yet. A test with no such name is counted by code alone.
- **Names in a note:** `sourced` is false where no source was seen using the name; `ambiguous` says what else the
  name can mean. `on` is whether accepting the draft as written includes it.
- **Tests:** `on` is whether accepting the draft as written expects the test. Sources disagree on some; the draft's
  `note` says where, and the owner ticks each test on or off. A `conditional` test (a differential line) is one a
  report may rightly leave out: it is never missing from a panel.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from collections.abc import Collection
from dataclasses import dataclass

from diagnoser import normalize

_KEY = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
_URL = re.compile(r"https?://\S+")


@dataclass(frozen=True)
class Source:
    body: str
    document: str
    year: int
    url: str
    lists: str  # what it counts as the panel, in the drafter's words
    read: bool = False  # the page gives no year of its own: `year` is when it was read

    def __post_init__(self) -> None:
        if not (self.body.strip() and self.document.strip() and self.lists.strip() and self.year > 0 and _URL.fullmatch(self.url)):
            raise ValueError("a source needs its body, document, year, web address and what it lists")


@dataclass(frozen=True)
class Test:
    key: str  # the same test has the same key in every panel
    label: str
    codes: tuple[str, ...]
    names: tuple[str, ...] = ()  # as reports print it
    on: bool = True
    conditional: bool = False

    def __post_init__(self) -> None:
        if not _KEY.fullmatch(self.key) or not self.label.strip():
            raise ValueError("a test needs its key and label")
        if not self.codes or not all(normalize.loinc_ok(c) for c in self.codes):
            raise ValueError("a test needs well-formed LOINC codes")


@dataclass(frozen=True)
class Name:
    text: str  # singular: a match takes a plural "s" too
    ambiguous: str = ""  # what else it can mean
    sourced: bool = True
    on: bool = True


@dataclass(frozen=True)
class Draft:
    panel_id: str  # stable, "pd-<slug>"
    name: str  # as a count prints it: "lipid panel: 1 of 4 tests"
    tests: tuple[Test, ...]
    names: tuple[Name, ...]
    sources: tuple[Source, ...]
    note: str
    conditional_word: str = ""  # what the conditional tests are together

    def __post_init__(self) -> None:
        if not (self.panel_id.startswith("pd-") and _KEY.fullmatch(self.panel_id[3:])):
            raise ValueError("a panel's id is pd-<slug>")
        if not (self.name.strip() and self.note.strip() and self.sources):
            raise ValueError("a panel needs its name, its note and a source")
        codes = [c for t in self.tests for c in t.codes]
        if len(set(codes)) != len(codes) or len({t.key for t in self.tests}) != len(self.tests):
            raise ValueError("a panel's tests don't share a key or a code")
        if len({n.text.casefold() for n in self.names}) != len(self.names):
            raise ValueError("a panel's names are each listed once")
        if not any(t.on and not t.conditional for t in self.tests) or not any(n.on for n in self.names):
            raise ValueError("a panel as drafted needs a test it expects and a name")
        if any(t.conditional for t in self.tests) != bool(self.conditional_word):
            raise ValueError("conditional tests, and only they, need a word for them")


# ---- the sources ------------------------------------------------------------------------------------------------

_CMS_URL = "https://www.cms.gov/Regulations-and-Guidance/Guidance/Transmittals/2019downloads/R4299CP.pdf"


def _cms(lists: str) -> Source:
    return Source("CMS", "Transmittal 4299, Change Request 11248 (the tests in each panel's billing code)", 2019, _CMS_URL, lists)


def _nlm(code: str, title: str, lists: str) -> Source:
    return Source("NLM (LOINC data)", f"LOINC panel {code}, {title}", 2026,
                  f"https://clinicaltables.nlm.nih.gov/loinc_form_definitions?loinc_num={code}", lists, read=True)


def _mlp(page: str, title: str, lists: str) -> Source:
    return Source("MedlinePlus (NLM)", title, 2026, f"https://medlineplus.gov/{page}", lists, read=True)


def _labcorp(page: str, title: str, lists: str) -> Source:
    return Source("Labcorp", f"{title} (one lab's test page)", 2026, f"https://www.labcorp.com/tests/{page}", lists, read=True)


# ---- the tests more than one panel holds ------------------------------------------------------------------------

_CBC = (
    Test("wbc", "White blood cells (WBC)", ("6690-2", "26464-8"), ("WBC", "White Blood Cell Count")),
    Test("rbc", "Red blood cells (RBC)", ("789-8", "26453-1"), ("RBC", "Red Cell Count")),
    Test("hemoglobin", "Hemoglobin", ("718-7", "20509-6"), ("Hemoglobin",)),
    Test("hematocrit", "Hematocrit", ("4544-3", "20570-8"), ("Hematocrit",)),
    Test("mcv", "MCV", ("787-2", "30428-7"), ("MCV",)),
    Test("mch", "MCH", ("785-6", "28539-5"), ("MCH",)),
    Test("mchc", "MCHC", ("786-4", "28540-3"), ("MCHC",)),
    Test("rdw", "RDW", ("788-0", "30385-9", "21000-5"), ("RDW",)),
    Test("platelets", "Platelets", ("777-3", "26515-7"), ("Platelets", "Platelet count", "PLT")),
    Test("mpv", "MPV", ("32623-1",), on=False),
)
_CBC_NOTE = ("Sources differ on RDW: the NLM's LOINC panel and Labcorp list it, MedlinePlus' encyclopedia page doesn't. MPV is in the "
             "LOINC panel but not in the other lists read, so it is off; tick it to expect it.")

_BASIC = (
    Test("glucose", "Glucose", ("2345-7", "2339-0", "1558-6"), ("Glucose",)),
    Test("bun", "Urea nitrogen (BUN)", ("3094-0", "6299-2"), ("BUN", "Blood urea nitrogen", "Urea Nitrogen")),
    Test("creatinine", "Creatinine", ("2160-0", "38483-4"), ("Creatinine",)),
    Test("sodium", "Sodium", ("2951-2", "2947-0"), ("Sodium",)),
    Test("potassium", "Potassium", ("2823-3", "6298-4"), ("Potassium",)),
    Test("chloride", "Chloride", ("2075-0", "2069-3"), ("Chloride",)),
    Test("co2", "Carbon dioxide or bicarbonate", ("2028-9", "1963-8", "20565-8"), ("Carbon Dioxide, Total", "CO2", "Bicarbonate")),
    Test("calcium", "Calcium", ("17861-6", "49765-1"), ("Calcium",)),
)
_BASIC_EXTRAS = (
    Test("egfr", "eGFR", ("98979-8", "62238-1", "33914-3", "48642-3", "48643-1", "98980-6", "69405-9", "77147-7", "50044-7", "70969-1",
                          "88293-6", "88294-4"), on=False),
    Test("bun-creatinine", "BUN/creatinine ratio", ("3097-3", "44734-2"), ("BUN/Creatinine Ratio",), on=False),
    Test("anion-gap", "Anion gap", ("33037-3", "1863-0"), on=False),
)
_BASIC_NOTE = ("Total carbon dioxide and bicarbonate count as one test, either one: that is the drafter's reading. eGFR, the BUN/creatinine ratio "
               "and the anion gap are often printed with the panel but aren't in the billing definition, so they are off.")

_PROTEIN = Test("total-protein", "Total protein", ("2885-2",), ("Protein, Total", "Total protein"))
_ALBUMIN = Test("albumin", "Albumin", ("1751-7", "61151-7", "61152-5"), ("Albumin",))
_BILIRUBIN = Test("bilirubin-total", "Total bilirubin", ("1975-2", "42719-5"), ("Bilirubin, Total", "Total bilirubin"))
_ALP = Test("alp", "Alkaline phosphatase (ALP)", ("6768-6",), ("Alkaline Phosphatase", "ALP"))
_AST = Test("ast", "AST", ("1920-8", "30239-8", "88112-8"), ("AST", "AST (SGOT)"))
_ALT = Test("alt", "ALT", ("1742-6", "1743-4", "1744-2"), ("ALT", "ALT (SGPT)"))

_EITHER = "a basic or a comprehensive metabolic panel"


# ---- the drafts -------------------------------------------------------------------------------------------------

DRAFTS: tuple[Draft, ...] = (
    Draft(
        "pd-lipid", "lipid panel",
        (
            Test("cholesterol-total", "Total cholesterol", ("2093-3",), ("Cholesterol, Total", "Total cholesterol", "Cholesterol")),
            Test("hdl", "HDL cholesterol", ("2085-9",), ("HDL Cholesterol", "HDL")),
            Test("triglycerides", "Triglycerides", ("2571-8", "3043-7", "12951-0"), ("Triglycerides",)),
            Test("ldl", "LDL cholesterol, calculated or direct", ("13457-7", "96259-7", "39469-2", "18262-6", "2089-1"),
                 ("LDL Chol Calc (NIH)", "LDL", "LDL (Direct)")),
            Test("vldl", "VLDL cholesterol", ("13458-5", "2091-7"), ("VLDL Cholesterol Cal", "VLDL"), on=False),
            Test("non-hdl", "Non-HDL cholesterol", ("43396-1",), on=False),
            Test("cholesterol-hdl-ratio", "Total cholesterol/HDL ratio", ("9830-1", "32309-7"), on=False),
            Test("ldl-hdl-ratio", "LDL/HDL ratio", ("11054-4",), on=False),
        ),
        (
            Name("lipid panel"), Name("lipid profile"),
            Name("lipids", "loose: any of the tests", sourced=False, on=False),
            Name("cholesterol panel", sourced=False, on=False),
            Name("cholesterol test", "may mean total cholesterol alone", sourced=False, on=False),
        ),
        (
            _cms("Total cholesterol, HDL and triglycerides (billing code 80061). No LDL."),
            _mlp("lab-tests/cholesterol-levels/", "Cholesterol Levels", "Total cholesterol, HDL, triglycerides and LDL."),
            _nlm("24331-1", "Lipid 1996 panel", "Total cholesterol, HDL, triglycerides, calculated LDL and VLDL, and two ratios."),
            _labcorp("303756/lipid-panel", "Lipid Panel", "Total cholesterol, HDL, triglycerides, calculated LDL and VLDL."),
        ),
        "Sources differ on LDL: the billing definition leaves it out, and the others list it. It is on here, so a full panel is 4 tests; untick "
        "it for 3. VLDL, non-HDL and the ratios are worked out from the others, so they are off.",
    ),
    Draft(
        "pd-cbc", "CBC", _CBC,
        (
            Name("CBC", "with or without a differential"), Name("complete blood count", "with or without a differential"),
            Name("full blood count", "with or without a differential"),
            Name("blood cell count", "also part of \"white blood cell count\", one test", on=False),
        ),
        (
            _nlm("58410-2", "CBC panel, blood by automated count", "The nine tests ticked here, MPV and PDW."),
            _mlp("ency/article/003642.htm", "CBC blood test (encyclopedia)", "The tests ticked here without RDW."),
            _mlp("lab-tests/complete-blood-count-cbc/", "Complete Blood Count (CBC)",
                 "Red and white cells, platelets, hemoglobin, hematocrit and MCV, as examples."),
            _labcorp("005009/complete-blood-count-cbc-with-differential", "Complete Blood Count (CBC) With Differential",
                     "A CBC with RDW, and a differential."),
        ),
        _CBC_NOTE + " PDW has no code checked here, so it is left out. A note that asks for a CBC with differential is matched by that "
        "panel, not by this one.",
    ),
    Draft(
        "pd-cbc-differential", "CBC with differential",
        (
            *_CBC,
            Test("neutrophils", "Neutrophils, % or count", ("770-8", "26511-6", "751-8", "26499-4", "753-4"), ("Neutrophils",), conditional=True),
            Test("lymphocytes", "Lymphocytes, % or count", ("736-9", "26478-8", "731-0", "26474-7", "732-8"), ("Lymphocytes",), conditional=True),
            Test("monocytes", "Monocytes, % or count", ("5905-5", "26485-3", "742-7", "26484-6"), ("Monocytes",), conditional=True),
            Test("eosinophils", "Eosinophils, % or count", ("713-8", "26450-7", "711-2", "26449-9"), ("Eosinophils",), conditional=True),
            Test("basophils", "Basophils, % or count", ("706-2", "30180-4", "704-7", "26444-0"), ("Basophils",), conditional=True),
            Test("immature-granulocytes", "Immature granulocytes, % or count", ("71695-1", "38518-7", "53115-2", "51584-1"),
                 on=False, conditional=True),
            Test("nucleated-rbc", "Nucleated red blood cells, % or count", ("58413-6", "771-6"), on=False, conditional=True),
        ),
        (
            Name("CBC with differential"), Name("complete blood count with differential"),
            Name("CBC w/ diff", sourced=False, on=False), Name("CBC/diff", sourced=False, on=False), Name("CBCD", sourced=False, on=False),
            Name("white blood cell differential count", "the differential alone, without the CBC", on=False),
            Name("differential", "also a \"differential diagnosis\"", on=False),
        ),
        (
            _nlm("57021-8", "CBC with auto differential panel",
                 "The CBC tests and the differential lines. A line is required only when the lab reports it and it isn't zero."),
            _mlp("lab-tests/blood-differential/", "Blood Differential", "Neutrophils, lymphocytes, monocytes, eosinophils and basophils."),
            _labcorp("005009/complete-blood-count-cbc-with-differential", "Complete Blood Count (CBC) With Differential",
                     "The CBC tests, with the differential as percentages and counts."),
        ),
        "The differential lines are conditional: a report may leave out a line that is zero, so one never counts as missing. The count says only "
        "whether the report has a differential. Immature granulocytes and nucleated red cells are common on reports but not in the LOINC panel, "
        "so they are off. " + _CBC_NOTE,
        conditional_word="differential",
    ),
    Draft(
        "pd-basic-metabolic", "basic metabolic panel", (*_BASIC, *_BASIC_EXTRAS),
        (
            Name("basic metabolic panel"), Name("BMP"),
            Name("chem 7", "the \"7\" is said to leave out calcium; the panel has 8 tests", on=False),
            Name("chem 8", sourced=False, on=False),
            Name("metabolic panel", _EITHER, on=False), Name("chemistry panel", _EITHER, on=False), Name("chemistry screen", _EITHER, on=False),
            Name("electrolyte panel", "also a smaller panel: sodium, potassium, chloride and carbon dioxide", on=False),
        ),
        (
            _cms("The eight tests ticked here (billing code 80048); 80047 has ionized calcium in place of total calcium."),
            _mlp("lab-tests/basic-metabolic-panel-bmp/", "Basic Metabolic Panel (BMP)", "The same eight."),
            _nlm("24321-2", "Basic metabolic 2000 panel, serum or plasma", "The same eight, with eGFR, the anion gap and a ratio."),
            _nlm("24320-4", "Basic metabolic 1998 panel, serum or plasma", "An older list, without calcium."),
        ),
        _BASIC_NOTE + " Ionized calcium has no code checked here, so it isn't counted.",
    ),
    Draft(
        "pd-comprehensive-metabolic", "comprehensive metabolic panel",
        (
            *_BASIC, _PROTEIN, _ALBUMIN, _BILIRUBIN, _ALP, _AST, _ALT, *_BASIC_EXTRAS,
            Test("globulin", "Globulin", ("10834-0", "2336-6"), on=False),
            Test("albumin-globulin-ratio", "Albumin/globulin ratio", ("1759-0",), on=False),
        ),
        (
            Name("comprehensive metabolic panel"), Name("CMP"), Name("chem 14"),
            Name("CMET", sourced=False, on=False),
            Name("metabolic panel", _EITHER, on=False), Name("chemistry panel", _EITHER, on=False), Name("chemistry screen", _EITHER, on=False),
            Name("chem panel", _EITHER, sourced=False, on=False),
        ),
        (
            _cms("The fourteen tests ticked here (billing code 80053)."),
            _mlp("lab-tests/comprehensive-metabolic-panel-cmp/", "Comprehensive Metabolic Panel (CMP)", "The same fourteen."),
            _nlm("24323-8", "Comprehensive metabolic 2000 panel, serum or plasma", "The same fourteen, with globulin, eGFR and ratios."),
        ),
        "The sources agree on the fourteen tests. " + _BASIC_NOTE + " Globulin and the albumin/globulin ratio are off for the same reason.",
    ),
    Draft(
        "pd-liver", "liver panel",
        (
            _ALBUMIN, _PROTEIN, _BILIRUBIN,
            Test("bilirubin-direct", "Direct bilirubin", ("1968-7", "15152-2", "29760-6"), ("Bilirubin, Direct",)),
            _ALP, _AST, _ALT,
            Test("ggt", "GGT", ("2324-2",), ("GGT",), on=False),
            Test("bilirubin-indirect", "Indirect bilirubin", ("1971-1",), on=False),
        ),
        (
            Name("liver panel"), Name("liver function panel"), Name("liver profile"), Name("hepatic function panel"),
            Name("LFP"),
            Name("LFT", "\"LFTs\" is loose: some lists add GGT, LDH or a clotting time, and it can mean lung function tests"),
            Name("liver function test", "loose: some lists add GGT, LDH or a clotting time"),
            Name("hepatic panel", "also a hepatitis (infection) panel", sourced=False, on=False),
            Name("liver enzymes", "usually ALT and AST alone, or with ALP and GGT", sourced=False, on=False),
        ),
        (
            _cms("The seven tests ticked here (billing code 80076)."),
            Source("CMS", "Local Coverage Determination L33907, Hepatic (Liver) Function Panel", 2021,
                   "https://www.cms.gov/medicare-coverage-database/view/lcd.aspx?lcdId=33907&ver=15", "The same seven."),
            _nlm("24325-3", "Hepatic function 2000 panel, serum or plasma", "The same seven."),
            _mlp("lab-tests/liver-function-tests/", "Liver Function Tests",
                 "A wider list: the seven's albumin, total protein, bilirubin, ALP, ALT and AST, with GGT, LDH and prothrombin time."),
        ),
        "Sources differ: the billing panel has seven tests, with direct bilirubin and total protein, and \"liver function tests\" is looser. A "
        "comprehensive metabolic panel holds six of the seven (all but direct bilirubin), so it counts as 6 of 7; untick direct bilirubin or "
        "total protein if your doctors don't mean them. LDH and prothrombin time have no code checked here, so they are left out.",
    ),
    Draft(
        "pd-thyroid", "thyroid panel",
        (
            Test("tsh", "TSH", ("3016-3", "11580-8", "11579-0"), ("TSH", "Thyroid stimulating hormone")),
            Test("t4-free", "Free T4", ("3024-7",), ("Free T4", "Free thyroxine")),
            Test("t4-total", "Total T4", ("3026-2",), ("Thyroxine (T4)", "Total T4"), on=False),
            Test("t3-free", "Free T3", ("3051-0",), ("Free T3",), on=False),
            Test("t3-total", "Total T3", ("3053-6",), ("Total T3", "Total triiodothyronine"), on=False),
            Test("t3-uptake", "T3 uptake", ("3050-2",), ("T3 Uptake (THBR)", "T3 resin uptake"), on=False),
            Test("t4-free-index", "Free T4 index", ("32215-6",), ("Free Thyroxine Index",), on=False),
        ),
        (
            Name("thyroid panel", "labs differ on its tests"), Name("thyroid profile", "labs differ on its tests"),
            Name("thyroid function test", "no fixed list of tests"),
            Name("TFT", "no fixed list of tests", sourced=False, on=False),
            Name("thyroid labs", "no fixed list of tests", sourced=False, on=False),
            Name("thyroid studies", "no fixed list of tests", sourced=False, on=False),
        ),
        (
            _nlm("24348-5", "Free T4 and TSH panel", "TSH and free T4."),
            Source("MedlinePlus (NLM)", "Thyroid function tests (encyclopedia)", 2026, "https://medlineplus.gov/ency/article/003444.htm",
                   "The most common: free T4, TSH and total T3."),
            _labcorp("000620/thyroid-profile-with-tsh", "Thyroid Panel With TSH", "TSH, total T4, T3 uptake and the free T4 index. No free T4."),
            Source("NIDDK (NIH)", "Thyroid Tests", 2017, "https://www.niddk.nih.gov/health-information/diagnostic-tests/thyroid",
                   "TSH, T4, T3 and antibodies; it defines no panel."),
        ),
        "No source fixes what a thyroid panel is, and the billing definitions have none. TSH and free T4 are on, as in the LOINC panel of that "
        "name; tick the tests your own doctors order. Thyroid antibodies have no code checked here, so they are left out.",
    ),
)


def draft_hash(draft: Draft) -> str:
    """A short hash of every field, kept with a decision so the page can say the draft changed since."""
    body = json.dumps(dataclasses.asdict(draft), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def accepted(draft: Draft, tests: Collection[str] | None = None, names: Collection[str] | None = None) -> dict:
    """The panel `panels.accept` records: the draft as written, or with the owner's own ticks (test keys, names).
    It copies every value it needs, and says whether the ticks differ from the draft's."""
    drafted_tests, drafted_names = {t.key for t in draft.tests if t.on}, {n.text for n in draft.names if n.on}
    tests = drafted_tests if tests is None else set(tests)
    names = drafted_names if names is None else set(names)
    if tests - {t.key for t in draft.tests} or names - {n.text for n in draft.names}:
        raise ValueError("only the draft's own tests and names can be ticked")
    kept = [t for t in draft.tests if t.key in tests]
    return {
        "panel_id": draft.panel_id, "name": draft.name, "draft_hash": draft_hash(draft),
        "tests": [{"key": t.key, "label": t.label, "codes": list(t.codes), "names": list(t.names), "conditional": t.conditional} for t in kept],
        "names": [n.text for n in draft.names if n.text in names],
        "conditional_word": draft.conditional_word if any(t.conditional for t in kept) else "",
        "sources": [{"body": s.body, "document": s.document, "year": s.year, "url": s.url} for s in draft.sources],
        "changed": tests != drafted_tests or names != drafted_names,
    }
