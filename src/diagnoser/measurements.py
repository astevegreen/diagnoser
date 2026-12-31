"""Measured values that aren't lab results: body scans, bone density, gut microbiome reports, sizes on an image, vital signs,
and the numbers of heart, lung, sleep, nerve, hearing, eye, EEG, allergy skin, bladder, gut and balance tests.

One record table, `measurements` (records.py), holds them all; `kind` says which sort a row is (`KINDS`). A test on
blood, urine, semen, stool or another sample with a conventional result stays in `lab_results` (contract.py draws the
line for the transcriber). Their values are read by `checks.measured_fields`, which keeps a minus sign, and checked
against the page by `checks.check_measurements`; `body_scans` charts the body and bone scans,
`vital_signs` the vital signs and `test_numbers` the tests' numbers.

A vital sign (kind `vital_sign`) also says where it was taken (`setting`, only when the document does) and the position
it prints. A blood pressure is transcribed as printed, "128/82", and checked against the page so; `split_pressure` then
makes its two rows. A value that isn't plainly two whole numbers stays the one row it is, with its text.

A positive allergy skin test is a row here and never an allergy of the person's (`checks.check_skin_allergies`). An allergy
blood test (IgE) and a urea breath test are lab results; a hydrogen or methane breath test is a gut test. A post-void
residual is a bladder test's when that test measured it, and an image's when an ultrasound report prints it.

What agents never see: `withheld` says whether a document's measurements stay out of every agent's view. One fetal or
obstetric row (a crown-rump length, a gestational age) with its date would date a pregnancy (AGENTS.md, Privacy). The
whole document's measurements go, since the rows beside it carry the same date. The owner's own pages show them.
The same holds for a questionnaire asked around a birth and for a culture of a pregnancy's sample, table by table
(`withheld_tables`).
Every agent-facing reader uses it: the cache's `withheld` column, or these functions for a record not yet in the cache.
"""

from __future__ import annotations

import re

from diagnoser import ideas

VITAL = "vital_sign"
EEG, SKIN, BLADDER, GUT, BALANCE = LESS_COMMON = ("eeg_test", "allergy_skin_test", "bladder_test", "gut_test", "balance_test")
# The numbers of a test that isn't a lab's: an ECG or an echocardiogram, spirometry, a sleep study, nerve conduction, an audiogram, an eye exam,
# and the less common ones: an EEG, an allergy skin test, urodynamics, manometry or a breath test, a caloric test or vHIT.
TESTS = ("heart_test", "lung_test", "sleep_test", "nerve_test", "hearing_test", "eye_test", *LESS_COMMON)
KINDS = ("body_composition", "bone_density", "microbiome", "imaging", VITAL, *TESTS, "other")
SETTINGS = ("clinic", "home")
KIND_LABELS = {
    "body_composition": "body composition", "bone_density": "bone density", "microbiome": "gut microbiome",
    "imaging": "imaging measurement", VITAL: "vital sign",
    "heart_test": "heart test", "lung_test": "lung test", "sleep_test": "sleep test", "nerve_test": "nerve test",
    "hearing_test": "hearing test", "eye_test": "eye test", EEG: "EEG", SKIN: "allergy skin test", BLADDER: "bladder function test",
    GUT: "gut motility or reflux test", BALANCE: "balance test", "other": "other",
}


def title(kind: str) -> str:
    """A kind's label as a heading; `str.capitalize` would write EEG as Eeg."""
    label = KIND_LABELS[kind]
    return label[:1].upper() + label[1:]


# The two controls of a skin test, whose rows are never an allergen's: named as one, or histamine or the plain liquid alone.
_CONTROL = re.compile(r"\bcontrols?\b", re.IGNORECASE)
_CONTROL_LIQUIDS = {"histamine", "saline", "glycerin", "glycerine", "glycerol", "diluent"}
_BESIDE_A_CONTROL = {"positive", "negative", "pos", "neg", "normal", "buffered", "glycerinated", "phosphate", "base", "dihydrochloride", "hcl", "solution", "mg", "ml",
                     "prick", "intradermal", "wheal", "flare"}
CONTROL_WORDS = _CONTROL_LIQUIDS | _BESIDE_A_CONTROL


def is_control(kind: str | None, name: str | None, section: str | None = None) -> bool:
    """Whether a skin test's row is its histamine or saline control, by its own words."""
    if kind != SKIN:
        return False
    words = set(re.findall(r"[^\W\d_]+", (name or "").casefold()))
    return bool(_CONTROL.search(f"{name or ''} | {section or ''}")) or bool(words & _CONTROL_LIQUIDS) and words <= _CONTROL_LIQUIDS | _BESIDE_A_CONTROL


def measured_under(row) -> str | None:
    """What a test's value was measured under, for a page: its section, the body position, and `control` for a skin test's control
    that doesn't say so itself."""
    row = dict(row)  # a cache from before `position` has no such column
    kind, name, section = row["kind"], row["name"], row.get("section")
    control = "control" if is_control(kind, name, section) and not _CONTROL.search(f"{name} | {section or ''}") else None
    return ", ".join(p for p in (section, row.get("position") if kind in TESTS else None, control) if p) or None


# Where a result belongs when it is printed like one of the other list's (contract.py draws the line). An allergy blood test and a
# urea breath test are lab results: one value of one sample. A hydrogen or methane breath test is a gut test: a series of values,
# each at its own time after one sugar, which a lab row has no field for.
_IGE = re.compile(r"\bs?ige\b|\bimmunocap\b|\brast\b|\bku[a]?/l\b", re.IGNORECASE)
_UREA_BREATH = re.compile(r"\burea\b|\bpylori\b|\bubt\b", re.IGNORECASE)
_SKIN_WORDS = re.compile(r"\b(?:wheal|flare|intradermal|skin[\s-]+(?:prick|puncture)|(?:skin|prick|puncture|patch|scratch)[\s-]+test(?:s|ing)?)\b", re.IGNORECASE)
_TUBERCULIN = re.compile(r"\btubercul\w*|\bmantoux\b|\btst\b|\bppd\b|\btb\b", re.IGNORECASE)
_BREATH_GAS = re.compile(r"\b(?:hydrogen|methane|h2|ch4)\b", re.IGNORECASE)


def is_lab_result(row: dict) -> bool:
    """Whether a transcribed measurement is a lab result by its own words: an IgE among the skin tests, a urea breath test among the gut's."""
    said = " ".join(str(row.get(k) or "") for k in ("name", "section", "method", "unit"))
    return bool(_IGE.search(said)) if row.get("kind") == SKIN else row.get("kind") == GUT and bool(_UREA_BREATH.search(said))


def is_test_result(lab: dict) -> bool:
    """Whether a transcribed lab result is a skin test's or a hydrogen or methane breath test's by its own words."""
    said = f"{lab.get('analyte') or ''} {lab.get('specimen') or ''}"
    if _SKIN_WORDS.search(said):
        return not (_TUBERCULIN.search(said) or _IGE.search(said))
    return bool(_BREATH_GAS.search(said)) and ("breath" in said.casefold() or str(lab.get("unit") or "").strip().casefold() == "ppm")


# Words that only an obstetric measurement, or a scan done for one, carries. Matching too much is the safe side here:
# the rows stay on the owner's pages, and agents only lose a measurement.
_OBSTETRIC = re.compile(
    r"\b(?:f(?:o)?et(?:al|us|uses)|gestation\w*|obstetric\w*|pregnan\w*|gravid\w*|prenatal|antenatal|perinatal|trimester\w*|"
    r"embryo\w*|twins?|breech|hadlock|confinement|yolk|crown[\s-]*rump|biparietal|occipito[\s-]*frontal|nuchal|amniotic|placent\w*|umbilical|ductus\s+venosus|"
    r"chorioni\w*|subchorionic|fund(?:al|us)\s+height|cephalic\s+index|femur\s+length|humerus\s+length|head\s+circumference|"
    r"deepest\s+(?:vertical\s+)?pocket|maximum\s+vertical\s+pocket|cervical\s+length|cervix\s+length|"
    r"(?:estimated\s+)?due\s+date|date\s+of\s+delivery|last\s+menstrual|mean\s+sac|sac\s+diameter|biophysical\s+profile|"
    r"nasal\s+bone|(?:post[\s-]?)?(?:menstrual|conception(?:al)?)\s+age|intrauterine\s+(?:growth|sac)|ob(?:[/-]?gyn)?|crl|efw|lmp|edd|iup|iugr)\b"
    r"|\b\d{1,2}\s*(?:w|wk|wks|weeks?)[\s,+]*\d\s*(?:d|days?)\b",
    re.IGNORECASE,
)
# Fetal biometry printed as its initials, `BPD (mm)` or `HC/AC`: read so on every kind but a body, bone or microbiome
# value, wherever they stand as a word. The one joint they also name is left out.
_OBSTETRIC_INITIALS = {"ac", "afi", "bpd", "bpp", "dvp", "edc", "ega", "fhr", "fl", "ga", "gs", "hc", "hl", "lvp", "msd", "mvp", "nt", "ob", "ofd", "sdp", "ys"}
_AC_JOINT = re.compile(r"\bA\.?C\.?\s+joints?\b", re.IGNORECASE)
_WEEKS = re.compile(r"\b(?:wks?|weeks?)\b|\d\s*w\b", re.IGNORECASE)  # an image is measured in weeks only to date a pregnancy
_SCANS = ("body_composition", "bone_density", "microbiome")  # whose document is about nothing else, so its notes aren't asked
# Kinds whose own words are enough to tell: "AC" is air conduction on an audiogram. A heart test isn't one: a fetal echo is.
_NO_INITIALS = (*_SCANS, *(t for t in TESTS if t != "heart_test"))
_ABDOMINAL = re.compile(r"\babdominal\s+circumference\b", re.IGNORECASE)  # a waist on a body scan
# A bladder or an anorectal test is often done after a birth and says so: with the test's date, that dates the birth.
_WHOSE = r"(?:(?:the|a|an|her|your|my|last|first|second|third|recent|previous|vaginal|normal|emergency|instrumental)\s+)"
_AFTER_BIRTH = re.compile(
    rf"\b(?:post[\s-]?(?:natal(?:ly)?|partum|delivery)|puerper\w*|obstetric\w*|child[\s-]?birth|c[\s/-]?sections?|c(?:a?e)sar(?:e|i)ans?|lscs|"
    rf"(?:vaginal|forceps|vacuum|ventouse|instrumental|operative|assisted)[\s-]+(?:births?|deliver(?:y|ies))|svds?|oasis\s+(?:repairs?|injur\w+)|"
    rf"ha(?:d|ving)\s+{_WHOSE}+(?:baby|child|son|daughter|twins)|(?:baby|child|son|daughter|twins?)\s+(?:was|were)\s+born|(?:giv(?:e|es|en|ing)|gave)\s+birth|birth\s+of|"
    rf"(?:after|following|at|during|with|from|before)\s+{_WHOSE}*deliver(?:y|ies)|(?:after|following)\s+{_WHOSE}*(?:birth|labou?r|baby|child)|"
    rf"since\s+(?:{_WHOSE}+(?:birth|labou?r|baby|child)|{_WHOSE}*delivery)|"
    rf"deliver(?:ed|ing|y\s+of)\s+{_WHOSE}*(?:healthy\s+)?(?:baby|child|infant|son|daughter|boy|girl|twins?)|"
    rf"perineal\s+(?:tears?|lacerations?|trauma)|(?:first|second|third|fourth|1st|2nd|3rd|4th)[\s-]+degree\s+(?:perineal\s+)?(?:tears?|lacerations?)|"
    rf"breast[\s-]?feeding|lactating|(?:her|your|my)\s+newborn|newborn\s+(?:baby|child|son|daughter|twins?)|nursing\s+(?:her|your|my|a|the)\s+(?:baby|child|infant|newborn|son|daughter|twins?)|episiotom\w*|lochia\w*)\b", re.IGNORECASE)


def _obstetric(row: dict) -> bool:
    texts = [str(row.get(k) or "") for k in ("name", "site", "section", "method", "value_raw", "value_text", "ref_text", "unit_raw", "position")]
    if _OBSTETRIC.search(" | ".join(texts)):
        return True
    if row.get("kind") in _NO_INITIALS:
        return False
    if any(_WEEKS.search(str(row.get(k) or "")) for k in ("name", "value_raw", "value_text", "unit_raw")):
        return True
    for t in texts[:4]:
        t = _AC_JOINT.sub(" ", t).casefold()
        words = {*re.findall(r"[a-z]+", t), re.sub(r"[^a-z]", "", t)}  # the second reads "B.P.D."
        if words & _OBSTETRIC_INITIALS or _ABDOMINAL.search(t):
            return True
    return False


def withheld(record: dict) -> bool:
    """Whether a document's measurements stay out of every agent's view: any of them, or an imaging study beside
    them, is fetal or obstetric. Document-wide, since the other rows carry the same date. Beside an EEG, a skin, bladder,
    gut or balance test, words that say a birth went before count as well (`_AFTER_BIRTH`).

    `rebuild` asks it of the verified record, so a row dropped later on the Rows page still counts. One corrected or
    dropped on Review was a misreading, and doesn't: the record no longer holds a word that says pregnancy."""
    rows = [m for m in record.get("measurements") or [] if isinstance(m, dict)]
    if not rows:
        return False
    if any(_obstetric(m) for m in rows):
        return True
    around = [str(record.get("doc_type") or "").replace("_", " "), *_texts(record, "imaging_studies", "modality", "region", "impression", "incidental")]
    if any(m.get("kind") not in _SCANS for m in rows):  # an ultrasound can say so only in its findings
        around += [*_texts(record, "notes", "section", "text"), *_texts(record, "conditions", "label"), *_texts(record, "follow_ups", "text"),
                   *_texts(record, "symptoms", *ideas.SYMPTOM_TEXT), *_texts(record, "ideas", *ideas.IDEA_TEXT)]
    if any(m.get("kind") in LESS_COMMON for m in rows):
        own = _texts(record, "measurements", "name", "site", "section", "method", "value_raw", "value_text", "ref_text", "position")
        if _AFTER_BIRTH.search(" | ".join([*around, *own])):
            return True
    return bool(_OBSTETRIC.search(" | ".join(around)))


# A questionnaire asked only around a birth, by its name or its initials.
_AROUND_BIRTH = re.compile(r"\b(?:post[\s-]?(?:natal|partum)|edinburgh|puerper\w*|matern\w*|epds|pdss|lochia\w*|obstetric\w*|cord[\s-]blood|products[\s-]of[\s-]conception|chorion\w*|decidua\w*)\b", re.IGNORECASE)
WITHHELD_TABLES = ("measurements", "questionnaires", "cultures", "susceptibilities")


def withheld_tables(record: dict) -> frozenset[str]:
    """The tables of a document whose rows stay out of every agent's view, as `withheld` says of its measurements.

    A score or a culture dates a pregnancy only by its own words, so only those are asked: a questionnaire's name, a
    culture's sample. A document's cultures and their antibiotics go together."""
    out = {"measurements"} if withheld(record) else set()
    for tables, columns in ((("questionnaires",), ("instrument", "subscale")), (("cultures", "susceptibilities"), ("test", "specimen", "result"))):
        said = " | ".join(t for table in tables for t in _texts(record, table, *columns))
        if _OBSTETRIC.search(said) or _AROUND_BIRTH.search(said):
            out.update(t for t in tables if record.get(t))
    return frozenset(out)


def _texts(record: dict, table: str, *columns: str) -> list[str]:
    return [str(r.get(c) or "") for r in record.get(table) or [] if isinstance(r, dict) for c in columns]


# ---- blood pressure ---------------------------------------------------------------------------------------------

_PRESSURE_NAME = re.compile(r"\b(?:B\.?\s?/?\s?Ps?|NIBP|blood\s+pressures?)\b|\bsystolic\s*(?:/|and|over)\s*diastolic\b", re.IGNORECASE)
_ONE_HALF = re.compile(r"\b(?:systolic|diastolic)\b", re.IGNORECASE)
_PRESSURE = re.compile(r"\s*([0-9]{2,3})\s*/\s*([0-9]{2,3})\s*(mm\s*\[?Hg\]?)?\s*", re.IGNORECASE)
HALVES = ("systolic", "diastolic")


def pressure(kind: str | None, name: str | None, value: str | None) -> tuple[str, str] | None:
    """The two numbers of a printed blood pressure, or None when the row isn't plainly one.

    Only a vital sign named as a blood pressure, with a value that is two whole numbers and nothing else ("<90/60" and
    "128/82/70" aren't), the first above the second: 82/128 is a misprint or a misread, and no half of it is kept as one."""
    if kind != VITAL or not _PRESSURE_NAME.search(name or "") or len({w.lower() for w in _ONE_HALF.findall(name or "")}) == 1:
        return None
    m = _PRESSURE.fullmatch(value or "")
    return (m.group(1), m.group(2)) if m and int(m.group(1)) > int(m.group(2)) else None


def split_pressure(row: dict) -> list[dict]:
    """A record row as one or two: a blood pressure becomes its systolic and its diastolic row, any other stays as it is.

    Everything printed beside the value goes on both. A printed range is kept as text only: "<120/80" is a pair as well,
    and neither bound is the other half's. A flag goes beside it in words, since the page doesn't say which half it is on."""
    halves = pressure(row.get("kind"), row.get("name"), row.get("value_raw"))
    if halves is None:
        return [row]
    rest = {k: v for k, v in row.items() if k not in ("value_text", "comparator", "ref_low", "ref_high", "flag")}
    if row.get("flag"):
        rest["ref_text"] = "; ".join(t for t in (row.get("ref_text"), f"flag printed for the pair: {row['flag']}") if t)
    unit = row.get("unit_raw") or _PRESSURE.fullmatch(row["value_raw"]).group(3)
    return [rest | {"name": f"{row['name']}, {half}", "value_raw": v, "value_num": float(v)} | ({"unit_raw": unit} if unit else {})
            for half, v in zip(HALVES, halves, strict=False)]


def is_pressure_half(row: dict) -> bool:
    """Whether a row is one half of a blood pressure this module split: its printed range is the pair's, not its own."""
    return row.get("kind") == VITAL and str(row.get("name") or "").endswith(tuple(f", {h}" for h in HALVES))
