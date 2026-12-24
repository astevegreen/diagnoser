"""Measured values that aren't lab results: body scans, bone density, gut microbiome reports, sizes on an image, vital signs,
and the numbers of heart, lung, sleep, nerve, hearing and eye tests.

One record table, `measurements` (records.py), holds them all; `kind` says which sort a row is (`KINDS`). A test on
blood, urine, semen, stool or another sample with a conventional result stays in `lab_results` (contract.py draws the
line for the transcriber). Their values are read by `checks.measured_fields`, which keeps a minus sign, and checked
against the page by `checks.check_measurements`; `body_scans` charts the body and bone scans,
`vital_signs` the vital signs and `test_numbers` the tests' numbers.

A vital sign (kind `vital_sign`) also says where it was taken (`setting`, only when the document does) and the position
it prints. A blood pressure is transcribed as printed, "128/82", and checked against the page so; `split_pressure` then
makes its two rows. A value that isn't plainly two whole numbers stays the one row it is, with its text.

What agents never see: `withheld` says whether a document's measurements stay out of every agent's view. One fetal or
obstetric row (a crown-rump length, a gestational age) with its date would date a pregnancy (AGENTS.md, Privacy). The
whole document's measurements go, since the rows beside it carry the same date. The owner's own pages show them.
The same holds for a questionnaire asked around a birth and for a culture of a pregnancy's sample, table by table
(`withheld_tables`).
Every agent-facing reader uses it: the cache's `withheld` column, or these functions for a record not yet in the cache.
"""

from __future__ import annotations

import re

VITAL = "vital_sign"
# The numbers of a test that isn't a lab's: an ECG or an echocardiogram, spirometry, a sleep study, nerve conduction, an audiogram, an eye exam.
TESTS = ("heart_test", "lung_test", "sleep_test", "nerve_test", "hearing_test", "eye_test")
KINDS = ("body_composition", "bone_density", "microbiome", "imaging", VITAL, *TESTS, "other")
SETTINGS = ("clinic", "home")
KIND_LABELS = {
    "body_composition": "body composition", "bone_density": "bone density", "microbiome": "gut microbiome",
    "imaging": "imaging measurement", VITAL: "vital sign",
    "heart_test": "heart test", "lung_test": "lung test", "sleep_test": "sleep test", "nerve_test": "nerve test",
    "hearing_test": "hearing test", "eye_test": "eye test", "other": "other",
}

# Words that only an obstetric measurement, or a scan done for one, carries. Matching too much is the safe side here:
# the rows stay on the owner's pages, and agents only lose a measurement.
_OBSTETRIC = re.compile(
    r"\b(?:f(?:o)?et(?:al|us|uses)|gestation\w*|obstetric\w*|pregnan\w*|gravid\w*|prenatal|antenatal|perinatal|trimester\w*|"
    r"embryo\w*|twins?|breech|hadlock|confinement|yolk|crown[\s-]*rump|biparietal|occipito[\s-]*frontal|nuchal|amniotic|placent\w*|umbilical|ductus\s+venosus|"
    r"chorioni\w*|subchorionic|fund(?:al|us)\s+height|cephalic\s+index|femur\s+length|humerus\s+length|head\s+circumference|"
    r"deepest\s+(?:vertical\s+)?pocket|maximum\s+vertical\s+pocket|cervical\s+length|cervix\s+length|"
    r"(?:estimated\s+)?due\s+date|date\s+of\s+delivery|last\s+menstrual|mean\s+sac|sac\s+diameter|biophysical\s+profile|"
    r"nasal\s+bone|menstrual\s+age|intrauterine\s+(?:growth|sac)|ob(?:[/-]?gyn)?|crl|efw|lmp|edd|iup|iugr)\b"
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
    them, is fetal or obstetric. Document-wide, since the other rows carry the same date.

    `rebuild` asks it of the verified record, so a row dropped later on the Rows page still counts. One corrected or
    dropped on Review was a misreading, and doesn't: the record no longer holds a word that says pregnancy."""
    rows = [m for m in record.get("measurements") or [] if isinstance(m, dict)]
    if not rows:
        return False
    if any(_obstetric(m) for m in rows):
        return True
    around = [str(record.get("doc_type") or "").replace("_", " "), *_texts(record, "imaging_studies", "modality", "region", "impression", "incidental")]
    if any(m.get("kind") not in _SCANS for m in rows):  # an ultrasound can say so only in its findings
        around += [*_texts(record, "notes", "section", "text"), *_texts(record, "conditions", "label"), *_texts(record, "follow_ups", "text")]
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
            for half, v in zip(HALVES, halves)]


def is_pressure_half(row: dict) -> bool:
    """Whether a row is one half of a blood pressure this module split: its printed range is the pair's, not its own."""
    return row.get("kind") == VITAL and str(row.get("name") or "").endswith(tuple(f", {h}" for h in HALVES))
