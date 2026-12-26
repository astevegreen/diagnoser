"""`diagnoser import`: FHIR bundles dropped in `inbox/` (M1.1, PLAN §6).

A bundle becomes one verified document, `verified/<profile>/<doc_id>.json`,
with `source_kind=fhir` and doc_id from the file's hash, so the same file
imported twice adds nothing. What it reads:

- `Observation` with a value: a `lab_results` row, and one more row per
  `component` with a value (blood pressure's systolic and diastolic), named
  and LOINC-coded by the component's own `code`, with its own range and flag.
  A `valueQuantity` comparator (`<0.5`) is kept in `comparator` and in
  `value_raw`; a `valueInteger` is a number; a boolean, range (`3-5 mg/dL`),
  ratio (`1:128`), dateTime, time or period is kept as printed text, like a
  string or a coded value. A `valueDateTime` or `valueTime` is stored as
  written, deliberately not moved to the profile's time zone: it is a result,
  not when the sample was taken. A `valueSampledData` (or a kind newer than
  R4, or a value not shaped as R4 says) is not read: the observation is
  counted apart, in the summary, as one "with a value we don't read", so the
  drop shows;
- an `Observation` in the category `vital-signs`: `measurements` rows of kind
  `vital_sign` instead, read the same way, with the body site and the method or
  device it names. A blood pressure given as one text ("128/82") is split as a
  read document's is. Where it was taken isn't said, so `setting` stays empty;
- `Immunization`, only one that is `completed`: an `immunizations` row (the
  vaccine, its CVX code, the date, dose number, manufacturer, body site and
  place). Not the lot number, nor who gave it;
- `Procedure`: a `procedures` row, `done` when `completed` and `planned` when
  in `preparation` (its name, code, date, body site, outcome and
  complications). Not who did it, nor its notes. Any other status, such as in
  progress or stopped, doesn't say it was done: skipped and counted;
- an `Observation` in the category `survey`: a `questionnaires` row when it says it is a total score, and nothing
  else (`survey_score`). The answer to a single question isn't imported into any list: a `QuestionnaireResponse`, a
  survey observation that isn't surely a total, and, in any category, an observation whose code, name or wording says
  it is one question's answer (`_is_answer`) are skipped and counted. An answer sent with no category, under a name
  that says none of this, can't be told from another observation and is read as one;
- an `Observation` of a culture: a `cultures` row (`culture`). An antibiotic tested against what grew is a
  `susceptibilities` row only when the bundle itself ties it to one culture that names its organism: as a component of
  it, by its `hasMember`, or by the antibiotic's own `derivedFrom`. Sharing a `DiagnosticReport` isn't enough, since
  that can hold two organisms; one with no such tie is skipped and counted, never imported without its organism;
- `FamilyMemberHistory`: a `family_history` row for each illness it lists, with
  the relative by relation only, never the name, birth date or address the
  resource may hold (family.py). An age is kept when it is given as an age,
  and the age at death only for an illness that contributed to it. One that is
  `entered-in-error` or `health-unknown`, or lists no illness, is skipped;
- `Condition`: a `conditions` row (free-text label, optional ICD-10). One whose verification is `provisional`,
  `differential` or `unconfirmed` is what a clinician suspects: an `ideas` row, never a condition. One with no
  verification counts as stated;
- `AllergyIntolerance`: an `allergies` row, `basis=clinician`; an `unconfirmed` one is marked `suspected`. One with
  no name in words is kept too, under the best name it has (`_allergen`): what set off a reaction, its code, or
  "unnamed allergy". One that says "No known allergies" and still names what set off a reaction is kept as that allergy,
  `suspected`, and its own note is kept beside it. So is a condition with no words whose ICD-10 code is an allergy's; any
  other condition with no words is a note that says it wasn't read (`UNREAD_CONDITION`), since its code may be one.
  Versions before 9 left some of these out, and versions before 11 kept one severity for all of an allergy's reactions, no
  notes, and only the allergy's own name when it had one. What such an import recorded stays as it is: `older_imports.py`
  reads the original again and asks the person about each one that differs;
- `MedicationStatement` and `MedicationRequest`: a `med_mentions` row (name,
  RxCUI when coded, dose, instructions). A statement is `med_list`, or
  `stopped` when its status says so; a request is `prescribed`.

A time with a zone (`2025-03-15T02:00:00Z`) is written in the profile's
time zone, with its offset (`2025-03-14T21:00:00-05:00`), so the first ten
characters are the local day that de-dup, the trend charts and the brief read:
an evening draw then joins its printed copy. The zone is the profile's entry in
machine.toml's `[time_zones]`, or this machine's own. A date, or a time
without a zone, is kept as written.

Identifiers are left out: the `Patient` resource is read only to pick the
profile (its names and identifiers matched against `private/identities.json`)
and is never written. Kept free text passes through the scrubber. Other
resources (`DiagnosticReport` adds nothing the observations lack, a
`Medication` is read only through a statement's own text) are counted as
skipped. So is a resource its own status says never held: an observation
`entered-in-error`, `cancelled` or only `registered`, and a condition or
allergy whose verification is `entered-in-error` or `refuted`, and a
vaccination or procedure that is `entered-in-error` or `not-done`. The date of
a vaccination or a procedure keeps the precision given: a year stays a year.

After a successful import the original file moves to
`imports/<profile>/fhir/<date>-<hash8>/`, so `inbox/` holds only what is left
to import. A file already imported, byte for byte, is moved out of the inbox
the same way (into the folder that already holds the identical copy) and adds
no rows. A bundle whose patient matches no profile, or more than one, stays
in `inbox/`; the owner assigns it on the page.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, tzinfo
from functools import lru_cache
from pathlib import Path

from diagnoser import allergy_words, cultures, family, ideas, questionnaires
from diagnoser.inventory import doc_id_for
from diagnoser.dates import date_precision, is_ahead
from diagnoser.layout import is_form_choices, is_junk
from diagnoser.measurements import VITAL, split_pressure
from diagnoser.paths import atomic_write_text, nfc
from diagnoser.scrub import MIN_PART, Scrubber, load_identities

# 2: integer, ratio, range, boolean, date and component values; 3: vital signs, vaccinations and procedures; 4: family history;
# 5: questionnaire scores and cultures; 6: an unconfirmed condition is an idea, and an unconfirmed allergy a suspected one;
# 7: an allergy with no name in words is kept; 8 and 9: so is what stands beside a "No known allergies", and a condition with
# no words; 10: a clinic's own code beside a "No known allergies" names no allergy; 11: each severity stands with its reaction
EXTRACTOR_VERSION = "fhir-import-11"
# The first version that reads an allergy as this one does. An older import's are compared with its original
# (older_imports.py), so raise this with any change to how `allergy` reads one.
ALLERGIES_SINCE = 11
LOINC = "http://loinc.org"
ICD10 = ("http://hl7.org/fhir/sid/icd-10-cm", "http://hl7.org/fhir/sid/icd-10")
RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"
RXNORM_NAMES = (RXNORM, "https://www.nlm.nih.gov/research/umls/rxnorm", "urn:oid:2.16.840.1.113883.6.88")
CVX = "http://hl7.org/fhir/sid/cvx"
# The code systems a procedure is coded in, and what the row calls each, the first found winning.
PROCEDURE_SYSTEMS = {
    "http://www.ama-assn.org/go/cpt": "CPT", "http://snomed.info/sct": "SNOMED CT",
    "http://www.cms.gov/Medicare/Coding/ICD10": "ICD-10-PCS", "http://hl7.org/fhir/sid/icd-10-pcs": "ICD-10-PCS",
    "https://www.cms.gov/Medicare/Coding/HCPCSReleaseCodeSets": "HCPCS", "http://www.ada.org/cdt": "CDT", LOINC: "LOINC",
}


@dataclass
class ImportReport:
    imported: int = 0
    already: int = 0
    to_check: dict[str, int] = field(default_factory=dict)  # profile -> how many of those have allergies that wait on Briefs (older_imports.py)
    unmatched: int = 0
    not_fhir: int = 0
    refused: int = 0
    rows: dict[str, int] = field(default_factory=lambda: dict.fromkeys(
        ("lab_results", "conditions", "allergies", "med_mentions", "measurements", "immunizations", "procedures", "family_history",
         "questionnaires", "cultures", "susceptibilities", "ideas"), 0))
    skipped_resources: int = 0
    unread_values: int = 0  # observations with a value (or a component's value) of a kind not read
    problems: list[str] = field(default_factory=list)  # inbox-relative names, for the log only


def _coding(concept: dict | None, systems) -> str | None:
    systems = (systems,) if isinstance(systems, str) else systems
    for c in (concept or {}).get("coding", []):
        if c.get("system") in systems and c.get("code"):
            return c["code"]
    return None


def _label(concept: dict | None) -> str | None:
    """A concept's words: its text, else a coding's display. Blank ones are none."""
    concept = concept or {}
    for said in (concept.get("text"), *(c.get("display") for c in concept.get("coding", []))):
        if isinstance(said, str) and said.strip():
            return said.strip()
    return None


_ZONED = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})")


def local_time(value, tz: tzinfo | None):
    """A FHIR dateTime with a zone, in `tz` (None: this machine's zone) with its offset; anything else as it was."""
    if not isinstance(value, str) or not _ZONED.fullmatch(value):
        return value
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(tz).isoformat()
    except (ValueError, OverflowError, OSError):  # out of range for this machine's clock
        return value


def _num_text(x) -> str:
    return format(x, "g") if isinstance(x, float) else str(x)


_NO_RESULT = {"entered-in-error", "cancelled", "registered"}  # a mistake, or no result yet
_NOT_HELD = {"entered-in-error", "refuted"}  # verificationStatus: a mistake, or ruled out


_SUSPECTED = {"unconfirmed", "provisional", "differential"}


def _verification(res: dict) -> set[str]:
    """The codes of the resource's verificationStatus."""
    status = res.get("verificationStatus") or {}
    if isinstance(status, str):  # before R4 a plain code
        return {status}
    return {c.get("code") for c in status.get("coding", [])}


def _not_held(res: dict) -> bool:
    """The resource's verificationStatus says it was a mistake or was refuted."""
    return bool(_verification(res) & _NOT_HELD)


def _unconfirmed(res: dict) -> bool:
    """The resource's verificationStatus says it is only suspected."""
    return bool(_verification(res) & _SUSPECTED)


UNREAD = object()  # a value of a kind this importer doesn't read (valueSampledData, or one newer than R4)
_VALUE_KEY = re.compile(r"value[A-Z]\w*")


def _quantity_text(q: dict | None) -> str | None:
    """A Quantity as printed: `<0.5 mg/L`; None without a number."""
    q = q or {}
    if q.get("value") is None:
        return None
    return f"{q.get('comparator') or ''}{_num_text(q['value'])} {q.get('unit') or q.get('code') or ''}".strip()


def _range_text(r: dict) -> str | None:
    """A Range as printed: `3-5 mg/dL`, `>=3 mg/dL` or `<=5 mg/dL`; the unit once when both ends share it."""
    low, high = r.get("low") or {}, r.get("high") or {}
    lo, hi = _quantity_text(low), _quantity_text(high)
    if lo and hi:
        unit = low.get("unit") or low.get("code")
        if unit and unit == (high.get("unit") or high.get("code")):
            return f"{_num_text(low['value'])}-{_num_text(high['value'])} {unit}"
        return f"{lo}-{hi}"
    return f">={lo}" if lo else f"<={hi}" if hi else None


def _period_text(p: dict) -> str | None:
    start, end = p.get("start"), p.get("end")
    if start and end:
        return f"{start} to {end}"
    return f"from {start}" if start else f"until {end}" if end else None


# The object-shaped kinds read as text, and the parts of each that are objects themselves.
_SHAPED = {"valueRange": ("low", "high"), "valueRatio": ("numerator", "denominator"), "valuePeriod": ()}


def _printed(holder: dict) -> str | None | object:
    """The text of a value kept as printed, None when the value is empty, UNREAD when its kind isn't read."""
    if "valueBoolean" in holder:
        v = holder["valueBoolean"]
        return ("true" if v else "false") if isinstance(v, bool) else UNREAD
    for key, parts in _SHAPED.items():
        if key in holder:
            v = holder[key]
            if not isinstance(v, dict) or any(not isinstance(v.get(p, {}), dict | None) for p in parts):
                return UNREAD  # not shaped as R4 says: counted, rather than refusing the whole bundle
            if key == "valueRange":
                return _range_text(v)
            if key == "valueRatio":
                num, den = _quantity_text(v.get("numerator")), _quantity_text(v.get("denominator"))
                return f"{num}:{den}" if num and den else None
            return _period_text(v)
    for key in ("valueDateTime", "valueTime"):
        if key in holder:
            v = holder[key]
            return v if isinstance(v, str) and v else None
    return UNREAD


def _value(holder: dict, scrub: Scrubber) -> dict | None | object:
    """The value fields of an Observation or one of its components: a dict, None when there is no value, or UNREAD."""
    if "valueQuantity" in holder:
        q = holder["valueQuantity"]
        if q.get("value") is None:
            return None
        comp = q.get("comparator")
        return {
            "comparator": comp,
            "value_num": q["value"],
            "value_raw": f"{comp or ''}{_num_text(q['value'])}",
            "unit_raw": q.get("unit") or q.get("code"),
        }
    if "valueInteger" in holder:
        v = holder["valueInteger"]
        if not isinstance(v, int) or isinstance(v, bool):
            return UNREAD
        return {"value_num": v, "value_raw": str(v)}
    if "valueString" in holder:
        return {"value_text": scrub(holder["valueString"]), "value_raw": scrub(holder["valueString"])}
    if "valueCodeableConcept" in holder:
        text = scrub(_label(holder["valueCodeableConcept"]))
        return {"value_text": text, "value_raw": text}
    if not any(_VALUE_KEY.fullmatch(k) for k in holder):
        return None
    text = _printed(holder)
    if text is None or text is UNREAD:
        return text
    text = scrub(text)
    return {"value_text": text, "value_raw": text}


def _ranges_and_flag(holder: dict, scrub: Scrubber) -> dict:
    """The first reference range and the first interpretation code of an Observation or a component."""
    item: dict = {}
    ranges = holder.get("referenceRange") or []
    if ranges:
        r = ranges[0]
        item |= {
            "ref_low": (r.get("low") or {}).get("value"),
            "ref_high": (r.get("high") or {}).get("value"),
            "ref_text": scrub(r.get("text")),
        }
    flags = [c.get("code") for i in holder.get("interpretation", []) for c in i.get("coding", []) if c.get("code")]
    if flags:
        item["flag"] = flags[0]
    return item


def lab_results(obs: dict, scrub: Scrubber) -> tuple[list[dict], bool]:
    """One Observation as `lab_results` items, and whether it held a value this importer doesn't read.

    The top-level value is one row; each `component` with a value is another, named and coded by the component's
    own `code`, with its own reference range and interpretation, and the Observation's time and specimen. No row
    when the status says there is no result.
    """
    if obs.get("status") in _NO_RESULT:
        return [], False
    shared: dict = {"collected_at": obs.get("effectiveDateTime") or (obs.get("effectivePeriod") or {}).get("start")}
    if obs.get("specimen", {}).get("display"):
        shared["specimen"] = scrub(obs["specimen"]["display"])
    rows, unread = [], False
    for holder, name in [(obs, "unnamed observation")] + [
        (c, "unnamed component") for c in obs.get("component") or [] if isinstance(c, dict)
    ]:
        value = _value(holder, scrub)
        if value is UNREAD:
            unread = True
            continue
        if value is None:
            continue
        item = {
            "analyte_raw": scrub(_label(holder.get("code"))) or name,
            "loinc": _coding(holder.get("code"), LOINC),
            **shared,
            **value,
            **_ranges_and_flag(holder, scrub),
        }
        rows.append({k: v for k, v in item.items() if v is not None})
    return rows, unread


def lab_result(obs: dict, scrub: Scrubber) -> dict | None:
    """The Observation's own value as a `lab_results` item (components left out), or None when there is none to read."""
    obs = {k: v for k, v in obs.items() if k != "component"}
    rows, _ = lab_results(obs, scrub)
    return rows[0] if rows else None


def _in_category(obs: dict, code: str) -> bool:
    groups = obs.get("category") or []
    codings = [c for g in (groups if isinstance(groups, list) else [groups]) if isinstance(g, dict) for c in g.get("coding") or []]
    return any(isinstance(c, dict) and c.get("code") == code for c in codings)


def _is_vital_sign(obs: dict) -> bool:
    return _in_category(obs, "vital-signs")


# ---- questionnaires: a total score, never the answer to one question ---------------------------------------------

# LOINC codes of a total score, and the questionnaire each names.
_TOTALS = {"44261-6": "PHQ-9", "55758-7": "PHQ-2", "70274-6": "GAD-7", "75626-2": "AUDIT-C"}
# LOINC codes of single questions: PHQ-9, GAD-7, AUDIT-C and the Columbia scale. Some systems send an answer with no category.
_QUESTIONS = {"44250-9", "44255-8", "44259-0", "44254-1", "44251-7", "44258-2", "44252-5", "44253-3", "44260-8", "69722-7",
              "69725-0", "68509-9", "69733-4", "69734-2", "69735-9", "69689-8", "69736-7", "68518-0", "68519-8", "68520-6",
              "93246-1", "93247-9", "93248-7", "93249-5", "93250-3", "93251-1", "93267-7", "93269-3"}
# A questionnaire's name in an observation that isn't its total: a part, a question, or a score that can't be told from one.
_NAMED = re.compile(r"\b(?:(?:PHQ|AUDIT|EPDS|BDI|MDQ|C-?SSRS)(?:[- ]?(?:\d+|C|II))?|GAD[- ]?[27]|PCL-?[5C])\b|\b(?i:columbia[- ]suicide|questionnaire)\b")
_ANTIBODY = re.compile(r"\banti-|antibod|\b(?:ab|abs|ig[agm])\b", re.IGNORECASE)  # GAD2 is also an antigen
_TOTAL_SCORE = re.compile(r"\s*\btotal (?:score|points)\b.*", re.IGNORECASE | re.DOTALL)


def _is_answer(holder: dict) -> bool:
    """Whether an Observation, or a component, is known to be the answer to one question of a questionnaire."""
    concept = holder.get("code") or {}
    said = [str(t) for t in (concept.get("text"), *(c.get("display") for c in concept.get("coding") or [])) if t]
    if _coding(concept, LOINC) in _TOTALS:
        return False
    return any(c.get("system") == LOINC and c.get("code") in _QUESTIONS for c in concept.get("coding") or []) or any(questionnaires.one_question(t) for t in said) or (
        any(_NAMED.search(t) and not _ANTIBODY.search(t) for t in said) and not any(_TOTAL_SCORE.search(t) for t in said))


def _is_total(obs: dict) -> bool:
    """Whether an observation of any category is a named questionnaire's total."""
    label = _label(obs.get("code")) or ""
    return _coding(obs.get("code"), LOINC) in _TOTALS or bool(_NAMED.search(label) and _TOTAL_SCORE.search(label))


def survey_score(obs: dict, scrub: Scrubber) -> dict | None:
    """A survey Observation as a `questionnaires` item: only one whose code or name says it is a total score, with a plain number."""
    if obs.get("status") in _NO_RESULT:
        return None
    label = scrub(_label(obs.get("code"))) or ""
    name = _TOTALS.get(_coding(obs.get("code"), LOINC)) or (" ".join(_TOTAL_SCORE.sub("", label).split()) if _TOTAL_SCORE.search(label) else "")
    value = _value(obs, scrub)
    if not name or not isinstance(value, dict) or value.get("comparator"):
        return None
    raw = value["value_raw"] + ("%" if value.get("unit_raw") == "%" else "")
    fields = questionnaires.score_fields(raw, None)
    if fields["score_num"] is None:
        return None
    severity = next((i["text"] for i in obs.get("interpretation") or [] if i.get("text")), None)
    item = {"instrument": name, "answered_at": obs.get("effectiveDateTime") or (obs.get("effectivePeriod") or {}).get("start"), **fields, "severity": scrub(severity)}
    return {k: v for k, v in item.items() if v is not None}


# ---- cultures, and the antibiotics tested against what grew ------------------------------------------------------

_CULTURE = re.compile(r"\bcultures?\b", re.IGNORECASE)
_TESTED = re.compile(r"\bsusceptibilit|\bMIC\b|\bminimum inhibitory", re.IGNORECASE)
# Words of a result that names no organism, and what an organism's own name may hold of them ("coagulase negative", "(ESBL positive)").
_NO_NAME = re.compile(r"\b(?:no|not|none|negative|positive|normal|mixed|flora|contamina\w*|pending|preliminary|final|see|growth|isolated|detected|present|absent|unknown|unidentified|other"
                      r"|sterile|abnormal|few|many|rare|light|moderate|heavy|bacteria|organisms?|pathogens?|gram|commensal\w*|\w*significant|cultures?|(?:non)?reactive|indeterminate"
                      r"|equivocal|invalid|rejected|cancell?ed|specimen|sample|tests?|results?|done|performed|colon(?:y|ies)|yes)\b", re.IGNORECASE)
_IN_A_NAME = re.compile(r"\([^)]*\)|\b(?:coagulase|lactose|oxidase)[\s-]+(?:negative|positive)\b|\b(?:esbl|kpc|mrsa|vre|cre)[\s-]+positive\b", re.IGNORECASE)
_CALL_WORDS = re.compile(r"\s*(?:(?:non[\s-]*)?(?:susceptible|sensitive|resistant)|intermediate|(?:SDD|NS|[SIR])\b)", re.IGNORECASE)
_CALL_CODES = {"S", "I", "R", "SDD", "NS"}


def _calls(holder: dict) -> list[str]:
    return [c["code"] for i in holder.get("interpretation") or [] for c in i.get("coding") or [] if c.get("code") in _CALL_CODES]


def _is_tested(holder: dict) -> bool:
    """An antibiotic tested against something that grew: by its name, or by a susceptible/resistant call with no range and no
    other words for a result: some systems send R for "Reactive", which is a lab result."""
    if _TESTED.search(_label(holder.get("code")) or ""):
        return True
    text = holder.get("valueString") or _label(holder.get("valueCodeableConcept"))
    return bool(_calls(holder)) and not holder.get("referenceRange") and (not text or bool(re.search(r"\d", text) or _CALL_WORDS.match(text)))


def _is_part(holder: dict, parent: dict) -> bool:
    """`_is_tested` for what the bundle ties to `parent`: under a culture, any susceptible/resistant call is an antibiotic's."""
    return _is_tested(holder) or bool(_calls(holder) and _CULTURE.search(_label(parent.get("code")) or ""))


def culture(obs: dict, scrub: Scrubber, tested: bool = False) -> dict | None:
    """A culture Observation as a `cultures` item, or None when it isn't one with words for a result. The organism is a coded
    value, or the text of one with antibiotics tied to it (`tested`), with no word of a result in it (`_NO_NAME`); any
    other text, such as "Sterile" or "Mixed flora", is the culture's `result` as written."""
    label = scrub(_label(obs.get("code"))) or ""
    value = _value(obs, scrub) if _CULTURE.search(label) and obs.get("status") not in _NO_RESULT else None
    text = value.get("value_text") if isinstance(value, dict) else None
    if not text or not re.search(r"[^\W\d_]", text):
        return None
    plain = _IN_A_NAME.sub(" ", text)
    named = ("valueCodeableConcept" in obs or (tested and len(text.split()) <= 6)) and bool(plain.strip()) and not _NO_NAME.search(plain)
    item = {"test": label, "specimen": scrub((obs.get("specimen") or {}).get("display")), "organism" if named else "result": text,
            "collected_at": obs.get("effectiveDateTime") or (obs.get("effectivePeriod") or {}).get("start")}
    return {k: v for k, v in item.items() if v is not None}


def antibiotic(holder: dict, grown: dict, scrub: Scrubber) -> dict | None:
    """One antibiotic against the organism of `grown`; None when the bundle gives neither a value nor a result."""
    name, _, how = (scrub(_label(holder.get("code"))) or "").partition(" [Susceptibility]")
    value, found = _value(holder, scrub), next(iter(_calls(holder)), None)
    if not name or not isinstance(value, dict | None):
        return None
    raw = (value or {}).get("value_raw")
    if raw and not re.search(r"\d", raw):  # "Susceptible": the result, not an amount
        found, raw = found or raw, None
    method = scrub(_label(holder.get("method"))) or re.sub(r"^\s*by\s+", "", how).strip()
    item = {k: grown[k] for k in ("organism", "specimen", "collected_at") if k in grown} | {
        "antibiotic": name, **(cultures.value_fields(raw, scrub) if raw else {}), "unit_raw": (value or {}).get("unit_raw") if raw else None,
        "result": found, "method": method or None}
    return None if cultures.says_nothing(cultures.SUSCEPTIBILITIES, item) else {k: v for k, v in item.items() if v is not None}


class Microbiology:
    """The bundle's cultures, and which antibiotic belongs to which: only by the links the bundle itself gives."""

    def __init__(self, bundle: dict, scrub: Scrubber):
        self.scrub, self.by_ref = scrub, {}
        observations = []
        for entry in bundle.get("entry", []):
            res = entry.get("resource")
            if not isinstance(res, dict) or res.get("resourceType") != "Observation":
                continue
            observations.append(res)
            for ref in (entry.get("fullUrl"), f"Observation/{res['id']}" if res.get("id") else None):
                if ref:
                    self.by_ref[ref] = None if ref in self.by_ref and self.by_ref[ref] is not res else res  # one name for two: neither
        self.members: dict[int, list[dict]] = {}  # an antibiotic's cultures
        for res in observations:
            for key in ("hasMember", "derivedFrom"):
                for link in res.get(key) or []:
                    other = self._at(link.get("reference") if isinstance(link, dict) else None)
                    if other is None or other is res:
                        continue
                    parent, child = (res, other) if key == "hasMember" else (other, res)
                    if _is_part(child, parent) and not any(p is parent for p in self.members.get(id(child), [])):
                        self.members.setdefault(id(child), []).append(parent)
        tied = {id(p) for parents in self.members.values() for p in parents}
        self.cultures: dict[int, dict] = {}
        for res in observations:
            parts = any(isinstance(c, dict) and _is_part(c, res) for c in res.get("component") or [])
            if not _is_tested(res) and (item := culture(res, scrub, tested=parts or id(res) in tied)):
                self.cultures[id(res)] = item

    def _at(self, ref) -> dict | None:
        ref = str(ref or "").split("/_history/")[0]
        return self.by_ref.get(ref) or self.by_ref.get("/".join(ref.split("/")[-2:]))

    def _alone(self, grown: dict) -> bool:
        """Whether no other culture here names the same organism of the same sample: a row couldn't say which of the two it is."""
        def same(c: dict) -> tuple:
            return tuple(" ".join((c.get(k) or "").casefold().split()) for k in ("organism", "specimen", "collected_at"))
        return sum(same(c) == same(grown) for c in self.cultures.values()) == 1

    def read(self, obs: dict) -> tuple[list[dict], list[dict], int] | None:
        """(cultures, susceptibilities, how many of its antibiotics or parts were left out), or None for an observation that is neither."""
        if obs.get("status") in _NO_RESULT:
            return None
        if grown := self.cultures.get(id(obs)):
            rows, left = [], 0
            for c in (c for c in obs.get("component") or [] if isinstance(c, dict)):
                row = antibiotic(c, grown, self.scrub) if _is_part(c, obs) and grown.get("organism") and self._alone(grown) else None
                rows += [row] if row else []
                left += row is None
            return [grown], rows, left
        if not _is_tested(obs) and id(obs) not in self.members:
            return None
        parents = [g for p in self.members.get(id(obs), []) if (g := self.cultures.get(id(p))) and g.get("organism")]
        row = antibiotic(obs, parents[0], self.scrub) if len(parents) == 1 and self._alone(parents[0]) else None
        return [], [row] if row else [], int(row is None)


def vital_signs(obs: dict, scrub: Scrubber) -> tuple[list[dict], bool]:
    """A vital-signs Observation as `measurements` items, read as `lab_results` reads one."""
    rows, unread = lab_results(obs, scrub)
    site, method, device = (v if isinstance(v := obs.get(k), dict) else {} for k in ("bodySite", "method", "device"))  # else left out
    around = {"kind": VITAL, "site": scrub(_label(site)), "method": scrub(_label(method) or device.get("display"))}
    out = []
    for r in rows:
        kept = {k: v for k, v in r.items() if k not in ("analyte_raw", "loinc", "collected_at", "specimen")}
        item = around | {"name": r["analyte_raw"], "measured_at": r.get("collected_at")} | kept
        out += split_pressure({k: v for k, v in item.items() if v is not None})
    return out, unread


def _event_date(value, tz: tzinfo | None) -> str | None:
    """The day, month or year something happened, as precisely as it is given; None for a date ahead or one not read."""
    got = str(local_time(value, tz) or "")[:10]
    return got if date_precision(got) and not is_ahead(got) else None


def immunization(res: dict, scrub: Scrubber, tz: tzinfo | None = None) -> dict | None:
    """A dose that was given; None for one refused, not done or entered by mistake, or without a name."""
    if res.get("status") != "completed" or res.get("notGiven") or res.get("wasNotGiven"):  # the last two from before R4
        return None
    name = scrub(_label(res.get("vaccineCode")))
    if not name:
        return None
    dose = next((p for p in res.get("protocolApplied") or [] if isinstance(p, dict)), {})
    number = dose.get("doseNumberPositiveInt") or dose.get("doseNumberString")
    item = {
        "vaccine": name,
        "cvx": _coding(res.get("vaccineCode"), CVX),
        "given_at": _event_date(res.get("occurrenceDateTime") or res.get("occurrenceString") or res.get("date"), tz),
        "dose": scrub(str(number)) if number else None,
        "manufacturer": scrub((res.get("manufacturer") or {}).get("display")),
        "site": scrub(_label(res.get("site"))),
        "given_where": scrub((res.get("location") or {}).get("display")),
        "status": "given",
    }
    return {k: v for k, v in item.items() if v is not None}


_PROCEDURE_STATUS = {"completed": "done", "preparation": "planned"}


def procedure(res: dict, scrub: Scrubber, tz: tzinfo | None = None) -> dict | None:
    """A procedure that was done or is ahead; None for any other status, or without a name."""
    status = _PROCEDURE_STATUS.get(res.get("status"))
    name = scrub(_label(res.get("code")))
    if status is None or not name or res.get("notPerformed") or res.get("notDone"):  # the last two from before R4
        return None
    code, system = next(((c["code"], PROCEDURE_SYSTEMS[c["system"]]) for c in res["code"].get("coding", [])
                         if c.get("code") and c.get("system") in PROCEDURE_SYSTEMS), (None, None))
    period = res.get("performedPeriod") or {}
    ended = [scrub(_label(c)) for c in [res.get("outcome"), *(res.get("complication") or [])]]
    item = {
        "name": name, "code": code, "code_system": system,
        "done_at": _event_date(res.get("performedDateTime") or period.get("start") or period.get("end") or res.get("performedString"), tz)
        if status == "done" else None,
        "site": "; ".join(s for b in res.get("bodySite") or [] if (s := scrub(_label(b)))) or None,
        "outcome": "; ".join(e for e in ended if e) or None,
        "status": status,
    }
    return {k: v for k, v in item.items() if v is not None}


_KIN_CODES = {  # HL7 v3 RoleCode, for a relationship given as a code alone
    "MTH": "mother", "NMTH": "natural mother", "FTH": "father", "NFTH": "natural father", "SIS": "sister", "NSIS": "natural sister", "HSIS": "half sister",
    "BRO": "brother", "NBRO": "natural brother", "HBRO": "half brother", "SIB": "sibling", "NSIB": "natural sibling", "HSIB": "half sibling",
    "DAU": "natural daughter", "DAUC": "daughter", "SON": "natural son", "SONC": "son", "CHILD": "child", "NCHILD": "natural child", "PRN": "parent",
    "GRMTH": "grandmother", "MGRMTH": "maternal grandmother", "PGRMTH": "paternal grandmother", "GRFTH": "grandfather", "MGRFTH": "maternal grandfather",
    "PGRFTH": "paternal grandfather", "GRPRN": "grandparent", "AUNT": "aunt", "MAUNT": "maternal aunt", "PAUNT": "paternal aunt", "UNCLE": "uncle",
    "MUNCLE": "maternal uncle", "PUNCLE": "paternal uncle", "COUSN": "cousin", "MCOUSN": "maternal cousin", "PCOUSN": "paternal cousin", "NIECE": "niece",
    "NEPHEW": "nephew", "FAMMEMB": "family member",
}
_AGE_UNITS = {"": "", **dict.fromkeys(("a", "y", "yr", "yrs", "year", "years"), ""), **dict.fromkeys(("mo", "mos", "month", "months"), " months"),
              **dict.fromkeys(("wk", "wks", "week", "weeks"), " weeks"), **dict.fromkeys(("d", "day", "days"), " days")}


def _age(value) -> str | None:
    """A FHIR Age as an age in words: `52`, `6 months`; None in a unit no age is told in."""
    if not isinstance(value, dict) or value.get("value") is None:
        return None
    unit = _AGE_UNITS.get(str(value.get("unit") or value.get("code") or "").strip(" .").casefold())
    return None if unit is None else family.age(_num_text(value["value"]) + unit)


def _own_name(res: dict) -> Scrubber:
    """Masks the name a FamilyMemberHistory gives its relative. A name that is a relation ("Mother") isn't one."""
    name = str(res.get("name") or "")
    return Scrubber([p for p in (name, *re.split(r"[\s,.-]+", name)) if len(p) >= MIN_PART and not family.relation(p)])


def relatives(res: dict, scrub: Scrubber) -> list[dict]:
    """Each illness of a FamilyMemberHistory, by the relation alone; none for one entered by mistake or not known. An import has
    no review screen, so an illness whose text can't be told from its denial is left out (`family.illness`)."""
    if res.get("status") in ("entered-in-error", "health-unknown"):
        return []
    kin = res.get("relationship") or {}
    codes = [_KIN_CODES.get(c.get("code")) for c in kin.get("coding", [])]
    relation = next((r for t in (kin.get("text"), *(c.get("display") for c in kin.get("coding", [])), *codes) if (r := family.relation(t))), family.RELATIVE)
    out, own = [], _own_name(res)
    for c in res.get("condition") or []:
        read = family.illness(family.undated(own(scrub(_label(c.get("code"))))) or "")
        if not read:
            continue
        began = c.get("onsetAge")
        item = {
            "relation": relation,
            "condition": read[0],
            "status": read[1],
            "onset_age": _age(began) or family.age(c.get("onsetString")),
            "death_age": (_age(res.get("deceasedAge")) or family.age(res.get("deceasedString"))) if c.get("contributedToDeath") is True else None,
        }
        out.append({k: v for k, v in item.items() if v is not None})
    return out


def condition(res: dict, scrub: Scrubber) -> dict | None:
    if _not_held(res):
        return None
    label = scrub(_label(res.get("code"))) or _unnamed_condition(res)
    if not label:
        return None
    status = _coding(res.get("clinicalStatus"), "http://terminology.hl7.org/CodeSystem/condition-clinical")
    item = {
        "label": label,
        "icd10": _coding(res.get("code"), ICD10),
        "status": status,
        "onset": res.get("onsetDateTime") or (res.get("onsetPeriod") or {}).get("start"),
    }
    return {k: v for k, v in item.items() if v is not None}


def _unnamed_condition(res: dict) -> str | None:
    """What to call a condition with no words, whose code says it is an allergy; None for any other."""
    code = _coding(res.get("code"), ICD10)
    return f"Allergy (ICD-10 {code})" if allergy_words.is_allergy_code(code) else None


UNREAD_CONDITION = "Condition with no name, which may be an allergy"  # a note's title


def _unread_condition(res: dict) -> str | None:
    """What a condition with no words says, for a person to look up: its codes. None for one that has words, never held, or
    is an allergy by its ICD-10 code."""
    if _not_held(res) or (_label(res.get("code")) or "").strip() or _unnamed_condition(res):
        return None
    codes = [f"{_system(c)} {c['code']}" for c in (res.get("code") or {}).get("coding", []) if c.get("code")]
    return (f"The export gives this condition a code and no words: {', '.join(codes)}. Look the code up, or ask the clinic that made the export."
            if codes else "The export gives this condition neither a name nor a code. Ask the clinic that made the export.")


# SNOMED CT's codes for a stated absence, which would otherwise read as the name of an allergy.
_NO_ALLERGY = {"716186003": "No known allergies", "409137002": "No known drug allergies", "429625007": "No known food allergies",
               "428607008": "No known environmental allergies", "160244002": "No known allergies"}
SNOMED = ("http://snomed.info/sct", "urn:oid:2.16.840.1.113883.6.96")
# The code systems whose code names a substance, so that one with no words still tells of an allergy beside a denial. A
# clinic's own code there is mostly the denial again, unless it can be read (`_readable`).
_UNII = ("http://fdasis.nlm.nih.gov", "https://fdasis.nlm.nih.gov", "urn:oid:2.16.840.1.113883.4.9")
_NAMES_SUBSTANCES = (*RXNORM_NAMES, *SNOMED, *ICD10, *_UNII, "http://hl7.org/fhir/sid/ndc", "http://www.whocc.no/atc",
                     "http://hl7.org/fhir/ndfrt", "http://va.gov/terminology/medrt", "http://hl7.org/fhir/sid/cvx")
UNNAMED = allergy_words.UNNAMED
# A clinic's own code that is a denial or names nothing: "NKDA1", "NOKNOWNALLERGY", "UNK", "ALLERGY1".
_DENIAL_CODE = re.compile(
    r"(?<![a-z])(?:nk[a-z]?a|none|nil|no|neg|negative)(?![a-z])|no[\W_]*(?:known|allerg)|"
    r"^[\W_\d]*(?:(?:drugs?|med\w*|foods?|env\w*)[\W_]*)?(?:allerg(?:y|ies|en)|alg|alrg|unk|unknown|oth|other|nos|null)?[\W_\d]*$", re.IGNORECASE)


def _readable(code) -> str | None:
    """A code that is a word ("PENICILLIN"), as an allergy's name; None for a number, an id or a denial."""
    code = str(code or "").strip()
    return code if re.search(r"[a-z]{3}", code, re.IGNORECASE) and not _DENIAL_CODE.search(code) and not re.fullmatch(r"(?=.*\d)[0-9a-f-]+", code, re.IGNORECASE) else None


def _system(coding: dict) -> str:
    system = str(coding.get("system") or "")
    return "RxNorm" if system in RXNORM_NAMES else "UNII" if system in _UNII else "SNOMED CT" if system in SNOMED else "ICD-10" if system in ICD10 else "code"


def _none_coded(coding: dict) -> str | None:
    """What a code for a stated absence says, whatever its words are: SNOMED CT's, or a clinic's own such as "no-known-allergies"."""
    code, system = str(coding.get("code") or ""), coding.get("system")
    if system in SNOMED or not system:
        return _NO_ALLERGY.get(code)
    own = system not in _NAMES_SUBSTANCES and not coding.get("display")
    return "No known allergies" if own and allergy_words.names(code) and allergy_words.says_none(code) else None


def _coded(concept: dict | None) -> str | None:
    """A concept with no words, by its code: "RxNorm 7980"."""
    for c in (concept or {}).get("coding", []):
        if code := c.get("code"):
            return _none_coded(c) or f"{UNNAMED} ({_system(c)} {code})"
    return None


def _by_code(concept: dict) -> str | None:
    """A concept with no words, as its first code that isn't a denial's: "SNOMED CT 39579001"."""
    return next((f"{_system(c)} {c['code']}" for c in concept.get("coding", []) if c.get("code") and not _none_coded(c)), None)


# Words around a substance's name that don't name it: "Allergy to penicillin (disorder)" is penicillin's.
_AROUND = frozenset("allergy allergies allergic allergen reaction adverse to of the an drug drugs medication medicine food environmental substance disorder "
                    "finding situation product propensity reactions intolerance hypersensitivity".split())


def _substance_words(name: str) -> frozenset[str]:
    return frozenset(re.findall(r"\w+", re.sub(r"\b(to|of)\s+a\s", r"\1 ", name.casefold()))) - _AROUND  # the "a" of "vitamin A" names it


def _allergen(res: dict) -> tuple[str, bool]:
    """The best name an AllergyIntolerance gives: its own words, with every other substance that a coding of it or a
    reaction names ("Drug allergy; Penicillin"), or its code. `substance` beside `reaction` is an older FHIR's `code`. True
    when it says there is none and still names what set one off, which is then the name."""
    own = [c for c in (res.get("code"), res.get("substance")) if c]
    codings = [c for concept in own for c in concept.get("coding", [])]
    denied = next(filter(None, map(_none_coded, codings)), None)  # the codes first: a denial's words may be in any language
    texts = [t for c in own if (t := (c.get("text") or "").strip())]
    names = [n for c in own if (n := _label(c))] or [n for c in own if (n := _coded(c))][:1]
    set_off = [n for r in res.get("reaction") or [] if (n := _label(r.get("substance")) or _coded(r.get("substance")))]
    if not denied and not (names and any(map(allergy_words.says_none, names))):
        causes = [r.get("substance") or {} for r in res.get("reaction") or []]
        said = [n for c in (*own, *causes) for n in (_label(c), *(_label({"coding": [d]}) for d in c.get("coding", []))) if n]
        kept: dict[object, str] = {}
        for n in said:
            if not allergy_words.says_none(n):
                kept.setdefault(_substance_words(n) or n.casefold(), n)
        named = any(_substance_words(n) for c in own for n in (_label(c) or "", *(str(d.get("display") or "") for d in c.get("coding", []))))
        if not kept:  # no words anywhere
            kept, named = {n: n for n in names}, True
        # A general name such as "Drug allergy" with a substance's code and no words for it: the code says which.
        for c in codings if not named else ():
            if c.get("system") in (*RXNORM_NAMES, *_UNII) and c.get("code") and not c.get("display"):
                kept.setdefault((n := f"{_system(c)} {c['code']}"), n)
        # A code with no words of its own, unless it is the code of a name that already says which substance it is.
        known = {o.get("code") for o in codings} if named else set()
        for c in (*(own if not known else ()), *causes):
            if not _label(c) and not any(d.get("code") in known for d in c.get("coding", [])) and (n := _by_code(c)):
                kept.setdefault(n, n)
        return "; ".join(kept.values()) or UNNAMED, False
    # Beside a denial, whatever else the resource names may be an allergy: any words, and a code of a system that names substances.
    beside = [c.get("display") or (_coded({"coding": [c]}) if c.get("system") in _NAMES_SUBSTANCES and not _none_coded(c) else None)
              or (None if c.get("system") in _NAMES_SUBSTANCES or _none_coded(c) else _readable(c.get("code"))) for c in codings]
    # The denial's own words, which speak of allergies in any language: a "Penicillin" there isn't one.
    meant = {str(c["display"]).strip().casefold() for c in codings if c.get("display") and _none_coded(c) and allergy_words.names(str(c["display"]))}
    caused = list(dict.fromkeys(n for n in (*texts, *set_off, *beside) if n and not allergy_words.says_none(n) and n.strip().casefold() not in meant))
    if caused:
        return "; ".join(caused), True
    return next((n for n in names if allergy_words.says_none(n)), denied), False


def allergy(res: dict, scrub: Scrubber) -> dict | None:
    if _not_held(res):
        return None
    name, denied = _allergen(res)
    substance = scrub(name) or UNNAMED
    reactions = res.get("reaction") or []

    def noted(notes) -> list:
        return [n.get("text") if isinstance(n, dict) else n for n in (notes if isinstance(notes, list) else [notes])]

    def plain(texts) -> list[str]:
        words = [t for w in texts if isinstance(w, str) and (t := (scrub(w) or "").strip())]
        return list({t.casefold(): t for t in words}.values())

    none = allergy_words.says_none(name)
    said = []  # (its manifestations, what else is said of it, its severity) for each reaction that says anything
    for r in reactions:
        one = plain(_label(m) or _by_code(m) for m in r.get("manifestation", []))
        more = [t for t in plain([r.get("description"), *noted(r.get("note"))]) if t.casefold() not in {o.casefold() for o in one}]
        if one or more or r.get("severity"):
            said.append((one, more, r.get("severity")))
    beside = plain(noted(res.get("note")))
    rated, danger = any(s for _one, _more, s in said), res.get("criticality")
    # The severity's own column is for the one reaction whose manifestations are all the text there is. A denial's
    # reaction with no words stays there too: it names nothing.
    alone = len(said) <= 1 and not any(more for _one, more, _s in said) and not beside and not (rated and danger == "high" and not none)
    if alone or (none and len(said) <= 1 and not any(one or more for one, more, _s in said)):
        told, severity = [t for one, _more, _s in said for t in one] + beside, next((s for _one, _more, s in said if s), None) or danger
    else:
        told, severity = [], None
        for one, more, s in said:
            if rated:  # each severity directly after the reaction it rates
                head, rest = (one, more) if one or not s else (more[:1], more[1:])
                told.append(", ".join([f"{', '.join(head) or 'reaction not named'} ({s})", *rest] if s else [*head, *rest]))
            else:
                told += [*one, *more]
        if danger and not none and (danger == "high" or not rated):  # how bad the next one could be: no severity
            told.append(f"criticality: {danger}")
        told += beside
    told = list(dict.fromkeys(told))
    item = {
        "substance": substance,
        "rxcui": _coding(res.get("code"), RXNORM_NAMES),
        "reaction": "; ".join(told) or None,
        "severity": severity,
        "basis": "clinician",
        "certainty": ideas.SUSPECTED if denied or _unconfirmed(res) else None,
    }
    return {k: v for k, v in item.items() if v is not None}


_STOPPED = {"stopped", "completed", "not-taken"}
_NEVER = {"entered-in-error"}  # recorded by mistake: not a mention at all
_NOT_PRESCRIBED = {"cancelled", "entered-in-error", "draft"}


def med_mention(res: dict, scrub: Scrubber) -> dict | None:
    """A MedicationStatement or MedicationRequest as a `med_mentions` item; None without a name, or when it never held."""
    status = res.get("status")
    if status in _NEVER or (res.get("resourceType") == "MedicationRequest" and status in _NOT_PRESCRIBED):
        return None
    concept = res.get("medicationCodeableConcept")
    name = scrub(_label(concept) or (res.get("medicationReference") or {}).get("display"))
    if not name:
        return None
    dosages = res.get("dosage") or res.get("dosageInstruction") or []
    d = dosages[0] if dosages and isinstance(dosages[0], dict) else {}
    rates = d.get("doseAndRate") or []
    q = (rates[0].get("doseQuantity") or {}) if rates and isinstance(rates[0], dict) else {}
    dose = f"{_num_text(q['value'])} {q.get('unit') or q.get('code') or ''}".strip() if q.get("value") is not None else None
    if res.get("resourceType") == "MedicationRequest":
        context = "prescribed"
    else:
        context = "stopped" if status in _STOPPED else "med_list"
    item = {"name_raw": name, "rxcui": _coding(concept, RXNORM_NAMES), "dose_raw": dose, "sig_raw": scrub(d.get("text")), "context": context}
    return {k: v for k, v in item.items() if v is not None}


def _resources(bundle: dict):
    for entry in bundle.get("entry", []):
        res = entry.get("resource")
        if isinstance(res, dict):
            yield res


def is_bundle(obj) -> bool:
    return isinstance(obj, dict) and obj.get("resourceType") == "Bundle" and isinstance(obj.get("entry"), list)


def match_profile(bundle: dict, identities: dict) -> str | None:
    """The one profile whose identities.json entries name the bundle's patient, else None."""
    patient_strings: set[str] = set()
    for res in _resources(bundle):
        if res.get("resourceType") != "Patient":
            continue
        for n in res.get("name", []):
            text = n.get("text") or " ".join([*n.get("given", []), n.get("family", "")]).strip()
            if text:
                patient_strings.add(nfc(text).casefold())
        for i in res.get("identifier", []):
            if i.get("value"):
                patient_strings.add(nfc(i["value"]).casefold())
    hits = set()
    for token, person in identities.get("profiles", {}).items():
        known = {nfc(s).casefold() for f in ("names", "identifiers") for s in person.get(f, [])}
        if known & patient_strings:
            hits.add(token)
    return hits.pop() if len(hits) == 1 else None


def bundle_record(bundle: dict, doc_id: str, scrub: Scrubber, machine: str, tz: tzinfo | None = None) -> tuple[dict, int, int]:
    """The verified document for a bundle, how many resources it skipped, and how many observations held a value it
    doesn't read (those are not also counted as skipped). Times are written in `tz` (`local_time`)."""
    labs, conds, algs, meds, skipped, unread = [], [], [], [], 0, 0
    vitals, vaccines, procedures, kin, scores, grown, tested, suspected = [], [], [], [], [], [], [], []
    notes = []
    try:
        micro = Microbiology(bundle, scrub)
    except (AttributeError, KeyError, TypeError):  # links or values not shaped as FHIR: read below as any observation is
        micro = None
    for res in _resources(bundle):
        kind = res.get("resourceType")
        item = None
        if kind == "Observation":
            if _in_category(res, "survey") or _is_answer(res) or _is_total(res):
                row = survey_score(res, scrub) if not _is_answer(res) else None
                skipped += len(res.get("component") or []) if row else 1
                if row:
                    row["answered_at"] = local_time(row.get("answered_at"), tz)
                    scores.append({k: v for k, v in row.items() if v is not None})
                continue
            if micro and (found := micro.read(res)):
                for rows, into in ((found[0], grown), (found[1], tested)):
                    into += [r | ({"collected_at": local_time(r["collected_at"], tz)} if "collected_at" in r else {}) for r in rows]
                skipped += found[2]
                continue
            if answers := [c for c in res.get("component") or [] if isinstance(c, dict) and _is_answer(c)]:
                skipped += len(answers)
                res = res | {"component": [c for c in res["component"] if not any(c is a for a in answers)]}
            read, when, into = (vital_signs, "measured_at", vitals) if _is_vital_sign(res) else (lab_results, "collected_at", labs)
            rows, partly_unread = read(res, scrub)
            unread += int(partly_unread)
            if not rows and not partly_unread:
                skipped += 1
            for row in rows:
                if when in row:
                    row[when] = local_time(row[when], tz)
                into.append(row)
            continue
        elif kind == "Condition":
            item = condition(res, scrub)
            target = conds
            if item is None and (said := _unread_condition(res)):
                notes.append({"section": UNREAD_CONDITION, "text": scrub(said)})
        elif kind == "AllergyIntolerance":
            item = allergy(res, scrub)
            target = algs
        elif kind in ("MedicationStatement", "MedicationRequest"):
            item = med_mention(res, scrub)
            target = meds
        elif kind in ("Immunization", "Procedure"):
            read, target = (immunization, vaccines) if kind == "Immunization" else (procedure, procedures)
            try:
                item = read(res, scrub, tz)
            except (AttributeError, KeyError, TypeError):  # not shaped as FHIR: skipped, as every one was before these were read
                item = None
        elif kind == "FamilyMemberHistory":
            try:
                rows = relatives(res, scrub)
            except (AttributeError, KeyError, TypeError):  # not shaped as FHIR
                rows = []
            kin += rows
            skipped += len(res["condition"]) - len(rows) if rows else 1
            continue
        elif kind == "Patient":
            continue
        if item is None:
            skipped += 1
        else:
            for key in ("collected_at", "onset"):
                if key in item:
                    item[key] = local_time(item[key], tz)
            if kind == "Condition" and _unconfirmed(res):
                item, target = ideas.from_condition(item, None), suspected
            target.append(item)
    dates = sorted(d[:10] for d in [x.get("collected_at") for x in labs] + [x.get("measured_at") for x in vitals]
                   + [x.get("answered_at") for x in scores] + [x.get("collected_at") for x in grown] if d)
    doc = {
        "doc_id": doc_id,
        "source_kind": "fhir",
        "doc_type": "fhir_bundle",
        "doc_date": dates[-1] if dates else None,
        "revision": 1,
        "machine": machine,
        "extractor_version": EXTRACTOR_VERSION,
        "lab_results": labs,
        "conditions": conds,
        "allergies": algs,
        "med_mentions": meds,
        "measurements": vitals or None,
        "immunizations": vaccines or None,
        "procedures": procedures or None,
        "family_history": kin or None,
        "questionnaires": scores or None,
        "cultures": grown or None,
        "susceptibilities": tested or None,
        "ideas": suspected or None,
        "notes": notes or None,
    }
    return {k: v for k, v in doc.items() if v is not None}, skipped, unread


def _nameless(resources: Iterable[dict]) -> Iterator[str]:
    """What a version before 9 may have left out of a file's allergies and conditions: an allergy with no name, one beside "No known allergies", and
    a condition with no words, each as this one tells it."""
    for res in resources:
        kind = res.get("resourceType")
        if kind == "Condition" and not _not_held(res) and not _label(res.get("code")):
            yield _unnamed_condition(res) or _unread_condition(res)
        elif kind == "AllergyIntolerance" and (row := allergy(res, Scrubber([]))):
            named = _label(res.get("code"))
            beside = [row["substance"], *(row[k] for k in ("reaction", "severity") if k in row)]
            if allergy_words.says_none(row["substance"]) and len(beside) == 1 or named and not allergy_words.says_none(named):
                continue  # nothing there to miss, or read by every version
            yield ": ".join(beside)


@lru_cache(maxsize=4096)  # as many as `older_imports` keeps documents: every page that lists allergies asks for them all
def _may_be_allergies(path: Path, _changed: int, sha_start: str) -> tuple[tuple[int, dict], ...] | None:
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest()[:len(sha_start)] != sha_start:
        return None
    return tuple((n, res) for n, res in enumerate(_resources(json.loads(data.decode("utf-8-sig"))))
                 if res.get("resourceType") in ("AllergyIntolerance", "Condition"))


def original(root: Path, profile: str, doc_id: str) -> tuple[tuple[int, dict], ...] | None:
    """The allergies and conditions in the file an import kept, each with its place among the file's resources; None when
    that file is gone or can't be read."""
    try:
        for folder in sorted((root / "imports" / profile / "fhir").glob(f"*-{doc_id[:8]}")):
            for path in sorted(p for p in folder.iterdir() if p.is_file()):
                if (found := _may_be_allergies(path, path.stat().st_mtime_ns, doc_id)) is not None:
                    return found
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    return None


def importer_version(rec: dict) -> int:
    """The importer's version that wrote a document; 0 when it isn't said."""
    m = re.fullmatch(r"fhir-import-(\d+)", str(rec.get("extractor_version") or ""))
    return int(m[1]) if m else 0


def label_as_given(concept: dict | None) -> str | None:
    """`_label` as the first versions had it: with the spaces around the words."""
    concept = concept or {}
    return concept.get("text") or next((c["display"] for c in concept.get("coding", []) if c.get("display")), None)


def read_again(res: dict, scrub: Scrubber, version: int = 0) -> tuple[dict, list[dict]] | None:
    """(an allergy as this version reads it, the rows an older version may have made of it, most likely first); None for a
    resource that names none. A condition with no words is one when its code is an allergy's; no older version kept it as an
    allergy, nor, before 7, an allergy with no name."""
    if res.get("resourceType") == "Condition":
        name = None if _not_held(res) or _label(res.get("code")) else _unnamed_condition(res)
        return ({"substance": name, "basis": "clinician", "certainty": ideas.SUSPECTED}, []) if name else None
    if (now := allergy(res, scrub)) is None:
        return None
    if 0 < version < 7 and not label_as_given(res.get("code")):
        return now, []
    reactions = res.get("reaction") or []
    sure = now.get("certainty") if version >= 6 else None
    was = []
    for label in (label_as_given, _label):
        row = {"reaction": "; ".join(t for r in reactions for m in r.get("manifestation", []) if (t := scrub(label(m)))) or None,
               "severity": next((r.get("severity") for r in reactions if r.get("severity")), None) or res.get("criticality"), "basis": "clinician"}
        names = dict.fromkeys(n for n in (scrub(label(res.get("code"))), now["substance"]) if n)
        was += [{"substance": n, "rxcui": code, "certainty": c} | row for n in names for code in dict.fromkeys((_coding(res.get("code"), RXNORM), now.get("rxcui")))
                for c in dict.fromkeys((sure, None, now.get("certainty")))]
    return now, [*was, now]


def told_once(res: dict) -> str | None:
    """How `left_out_allergies` tells of one resource, or None."""
    return next(_nameless([res]), None)


def left_out_allergies(root: Path, profile: str, doc_id: str, rec: dict) -> list[str] | None:
    """The allergies an import by a version before 9 may have left out, from the original it kept; [] for a newer one's, and None
    when they can't be known because the original is gone or can't be read."""
    if importer_version(rec) >= 9:
        return []
    if (found := original(root, profile, doc_id)) is None:
        return None
    try:
        kept = {": ".join(a[k] for k in ("substance", "reaction", "severity") if k in a) for a in rec.get("allergies") or []}
        kept |= {c.get("label") for c in rec.get("conditions") or []} | {n.get("text") for n in rec.get("notes") or []}
        return [n for n in _nameless(res for _n, res in found) if n not in kept]
    except (ValueError, AttributeError, TypeError, KeyError):
        return None


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _archive(src: Path, root: Path, profile: str, sha: str, today: str) -> None:
    """Move an imported file to imports/<profile>/fhir/<date>-<hash8>/, or drop it if that copy exists."""
    base = root / "imports" / profile / "fhir"
    existing = next((d for d in sorted(base.glob(f"*-{sha[:8]}")) if d.is_dir()), None) if base.is_dir() else None
    dest_dir = existing or base / f"{today}-{sha[:8]}"
    dest_dir.mkdir(parents=True, exist_ok=True)
    for f in dest_dir.iterdir():
        if f.is_file() and _sha256(f) == sha:
            src.unlink()  # an identical copy is already archived: nothing is lost
            return
    dest = dest_dir / src.name
    n = 1
    while dest.exists():
        dest = dest_dir / f"{src.stem} ({n}){src.suffix}"
        n += 1
    shutil.move(src, dest)


def _archive_or_report(rep: ImportReport, name: str, path: Path, root: Path, profile: str, sha: str, today: str) -> None:
    """Archive one file; a failed move or unlink is a problem for the log and the file stays in inbox/, the run goes on."""
    try:
        _archive(path, root, profile, sha, today)
    except OSError:
        rep.problems.append(f"{name}: imported, but could not be moved out of inbox/; left there for the next run")


def run_import(root: Path, machine: str, today: str | None = None, zones: dict[str, tzinfo | None] | None = None) -> ImportReport:
    """Import every bundle in the inbox. `zones` gives a profile's time zone; one not in it uses this machine's."""
    today = today or date.today().isoformat()
    zones = zones or {}
    rep = ImportReport()
    inbox = root / "inbox"
    ids_path = root / "private" / "identities.json"
    identities = scrub = None  # loaded at the first new bundle, so nothing else waits on the list
    for path in sorted(inbox.iterdir() if inbox.is_dir() else [], key=lambda p: p.name):
        name = nfc(path.name)
        if not path.is_file() or is_junk(name) or is_form_choices(name) or name.lower().endswith((".gsheet", ".tmp")):
            continue
        if not name.lower().endswith(".json"):
            rep.not_fhir += 1
            continue
        try:
            bundle = json.loads(path.read_text(encoding="utf-8-sig"))  # some exporters write a BOM
        except (UnicodeDecodeError, json.JSONDecodeError):
            rep.not_fhir += 1
            rep.problems.append(f"{name}: not JSON")
            continue
        if not is_bundle(bundle):
            rep.not_fhir += 1
            continue
        sha = _sha256(path)
        doc_id = doc_id_for(sha)
        existing = sorted((root / "verified").glob(f"*/{doc_id}.json"))
        if existing:  # archived under the profile that owns the verified document, whatever matches today
            rep.already += 1
            _archive_or_report(rep, name, path, root, owner := existing[0].parent.name, sha, today)
            from diagnoser import older_imports

            if older_imports.to_check(root, owner, doc_id):
                rep.to_check[owner] = rep.to_check.get(owner, 0) + 1
            continue
        if scrub is None:
            identities, scrub = load_identities(ids_path), Scrubber.from_identities(ids_path)
        try:
            profile = match_profile(bundle, identities)
            doc, skipped, unread = bundle_record(bundle, doc_id, scrub, machine, zones.get(profile)) if profile else (None, 0, 0)
        except (AttributeError, TypeError, KeyError):
            rep.refused += 1
            rep.problems.append(f"{name}: a resource isn't shaped as FHIR R4 expects")
            continue
        if profile is None:
            rep.unmatched += 1
            rep.problems.append(f"{name}: the patient matches no profile, or more than one; assign it on the page")
            continue
        text = json.dumps(doc, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
        left = scrub.survivors(text)
        if left:  # PLAN §4.2: the check runs again before anything is written
            rep.refused += 1
            rep.problems.append(f"{name}: an identifier survived scrubbing ({', '.join(left)}); nothing written")
            continue
        target = root / "verified" / profile / f"{doc_id}.json"
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(target, text)
        rep.imported += 1
        rep.skipped_resources += skipped
        rep.unread_values += unread
        for table in rep.rows:
            rep.rows[table] += len(doc.get(table, []))
        _archive_or_report(rep, name, path, root, profile, sha, today)
    return rep


def said_again(rep: ImportReport) -> str:
    """What to say of the files that were in already, or ""."""
    if not rep.already:
        return ""
    text = f"{rep.already} health-record file(s) are already in, so nothing was added from them"
    if rep.to_check:
        text += (f". The allergies of {sum(rep.to_check.values())} of them need checking: open Briefs and look under Allergies "
                 f"(profile {', '.join(sorted(rep.to_check))})")
    return text


def summary(rep: ImportReport) -> str:
    r = rep.rows
    unread = f", {rep.unread_values} observation(s) with a value we don't read" if rep.unread_values else ""
    return (
        f"Imported {rep.imported} FHIR bundle(s): {r['lab_results']} lab result(s), {r['conditions']} condition(s), "
        f"{r['allergies']} allerg(ies), {r['med_mentions']} medication mention(s), "
        f"{r['measurements']} vital sign(s), {r['immunizations']} vaccination(s), {r['procedures']} procedure(s), {r['family_history']} family history row(s), "
        f"{r['questionnaires']} questionnaire score(s), {r['cultures']} culture result(s), {r['susceptibilities']} antibiotic(s) tested, {r['ideas']} suspected condition(s) kept as ideas; {rep.skipped_resources} resource(s) skipped{unread}. "
        f"{rep.already} already imported, {rep.unmatched} not matched to a profile, "
        f"{rep.refused} refused, {rep.not_fhir} other file(s) left in inbox/."
        + (f" {again}." if (again := said_again(rep)) else "")
    )
