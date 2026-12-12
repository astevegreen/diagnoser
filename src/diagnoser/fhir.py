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
- `Condition`: a `conditions` row (free-text label, optional ICD-10);
- `AllergyIntolerance`: an `allergies` row, `basis=clinician`;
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
allergy whose verification is `entered-in-error` or `refuted`.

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
from dataclasses import dataclass, field
from datetime import date, datetime, tzinfo
from pathlib import Path

from diagnoser.inventory import doc_id_for
from diagnoser.layout import is_junk
from diagnoser.paths import atomic_write_text, nfc
from diagnoser.scrub import Scrubber, load_identities

EXTRACTOR_VERSION = "fhir-import-2"  # 2: integer, ratio, range, boolean, date and component values
LOINC = "http://loinc.org"
ICD10 = ("http://hl7.org/fhir/sid/icd-10-cm", "http://hl7.org/fhir/sid/icd-10")
RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"
SKIP_INBOX = {"phone", "form_choices.json"}


@dataclass
class ImportReport:
    imported: int = 0
    already: int = 0
    unmatched: int = 0
    not_fhir: int = 0
    refused: int = 0
    rows: dict[str, int] = field(default_factory=lambda: {"lab_results": 0, "conditions": 0, "allergies": 0, "med_mentions": 0})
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
    concept = concept or {}
    if concept.get("text"):
        return concept["text"]
    for c in concept.get("coding", []):
        if c.get("display"):
            return c["display"]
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


def _not_held(res: dict) -> bool:
    """The resource's verificationStatus says it was a mistake or was refuted."""
    status = res.get("verificationStatus") or {}
    if isinstance(status, str):  # before R4 a plain code
        return status in _NOT_HELD
    return any(c.get("code") in _NOT_HELD for c in status.get("coding", []))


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


def condition(res: dict, scrub: Scrubber) -> dict | None:
    if _not_held(res):
        return None
    label = scrub(_label(res.get("code")))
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


def allergy(res: dict, scrub: Scrubber) -> dict | None:
    if _not_held(res):
        return None
    substance = scrub(_label(res.get("code")))
    if not substance:
        return None
    reactions = res.get("reaction") or []
    manifest = [scrub(_label(m)) for r in reactions for m in r.get("manifestation", [])]
    severity = next((r.get("severity") for r in reactions if r.get("severity")), None) or res.get("criticality")
    item = {
        "substance": substance,
        "rxcui": _coding(res.get("code"), RXNORM),
        "reaction": "; ".join(m for m in manifest if m) or None,
        "severity": severity,
        "basis": "clinician",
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
    item = {"name_raw": name, "rxcui": _coding(concept, RXNORM), "dose_raw": dose, "sig_raw": scrub(d.get("text")), "context": context}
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
    for res in _resources(bundle):
        kind = res.get("resourceType")
        item = None
        if kind == "Observation":
            rows, partly_unread = lab_results(res, scrub)
            unread += int(partly_unread)
            if not rows and not partly_unread:
                skipped += 1
            for row in rows:
                if "collected_at" in row:
                    row["collected_at"] = local_time(row["collected_at"], tz)
                labs.append(row)
            continue
        elif kind == "Condition":
            item = condition(res, scrub)
            target = conds
        elif kind == "AllergyIntolerance":
            item = allergy(res, scrub)
            target = algs
        elif kind in ("MedicationStatement", "MedicationRequest"):
            item = med_mention(res, scrub)
            target = meds
        elif kind == "Patient":
            continue
        if item is None:
            skipped += 1
        else:
            for key in ("collected_at", "onset"):
                if key in item:
                    item[key] = local_time(item[key], tz)
            target.append(item)
    dates = sorted(x["collected_at"][:10] for x in labs if x.get("collected_at"))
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
    }
    return {k: v for k, v in doc.items() if v is not None}, skipped, unread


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
        if not path.is_file() or is_junk(name) or name in SKIP_INBOX or name.lower().endswith((".gsheet", ".tmp")):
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
            _archive_or_report(rep, name, path, root, existing[0].parent.name, sha, today)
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


def summary(rep: ImportReport) -> str:
    r = rep.rows
    unread = f", {rep.unread_values} observation(s) with a value we don't read" if rep.unread_values else ""
    return (
        f"Imported {rep.imported} FHIR bundle(s): {r['lab_results']} lab result(s), {r['conditions']} condition(s), "
        f"{r['allergies']} allerg(ies), {r['med_mentions']} medication mention(s); {rep.skipped_resources} resource(s) skipped{unread}. "
        f"{rep.already} already imported, {rep.unmatched} not matched to a profile, "
        f"{rep.refused} refused, {rep.not_fhir} other file(s) left in inbox/."
    )
