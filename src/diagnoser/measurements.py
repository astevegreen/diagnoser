"""Measured values that aren't lab results: body scans, bone density, gut microbiome reports, sizes on an image.

One record table, `measurements` (records.py), holds them all; `kind` says which sort a row is (`KINDS`). A test on
blood, urine, semen, stool or another sample with a conventional result stays in `lab_results` (contract.py draws the
line for the transcriber). Their values are read by `checks.measured_fields`, which keeps a minus sign, and checked
against the page by `checks.check_measurements`; `body_scans` charts the body and bone scans.

What agents never see: `withheld` says whether a document's measurements stay out of every agent's view. One fetal or
obstetric row (a crown-rump length, a gestational age) with its date would date a pregnancy (AGENTS.md, Privacy). The
whole document's measurements go, since the rows beside it carry the same date. The owner's own pages show them.
Every agent-facing reader uses it: the cache's `withheld` column, or this function for a record not yet in the cache.
"""

from __future__ import annotations

import re

KINDS = ("body_composition", "bone_density", "microbiome", "imaging", "other")
KIND_LABELS = {
    "body_composition": "body composition", "bone_density": "bone density", "microbiome": "gut microbiome",
    "imaging": "imaging measurement", "other": "other",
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
_NEVER_OBSTETRIC = ("body_composition", "bone_density", "microbiome")  # kinds whose own words are enough to tell
_ABDOMINAL = re.compile(r"\babdominal\s+circumference\b", re.IGNORECASE)  # a waist on a body scan


def _obstetric(row: dict) -> bool:
    texts = [str(row.get(k) or "") for k in ("name", "site", "section", "method", "value_raw", "value_text", "ref_text", "unit_raw")]
    if _OBSTETRIC.search(" | ".join(texts)):
        return True
    if row.get("kind") in _NEVER_OBSTETRIC:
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
    if any(m.get("kind") not in _NEVER_OBSTETRIC for m in rows):  # an ultrasound can say so only in its findings
        around += [*_texts(record, "notes", "section", "text"), *_texts(record, "conditions", "label"), *_texts(record, "follow_ups", "text")]
    return bool(_OBSTETRIC.search(" | ".join(around)))


def _texts(record: dict, table: str, *columns: str) -> list[str]:
    return [str(r.get(c) or "") for r in record.get(table) or [] if isinstance(r, dict) for c in columns]
