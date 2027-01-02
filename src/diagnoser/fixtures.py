"""Synthetic fixtures: a whole fake machine in a temporary folder (PLAN §7).

Every name, number and address here is invented. The tree has:

- a repo (with `.local/`), an app-data folder and a home folder;
- a data root under `home/My Drive/Diagnoser`, laid out by `init`;
- a raw root for profile `pa`, with a digital PDF, an image-only scan, a scan
  with an invisible text layer, a folder and a file named in NFD, and the OS
  junk that Apple and Windows devices leave (AppleDouble `._*`, .DS_Store,
  Thumbs.db, desktop.ini);
- a spouse profile `pb`, whose raw root is a shared folder reached through
  `.shortcut-targets-by-id`, as Drive for desktop streams it;
- a household raw root `hh1` that both profiles list, so the owner assigns
  each document's profile on the page (M1.0);
- the M1.0 inventory cases (`INVENTORY_CASES`): a packet mixing digital,
  scanned and blank pages, a report printed on a full-page letterhead image,
  OCR text drawn under the scan image, a byte-for-byte duplicate, a phone
  photo, an encrypted PDF, a corrupt one, a Word file, and a file that isn't a document;
- a fake FHIR bundle, a fake Takeout-style zip and a fake Garmin account
  export (`garmin_export`) in `downloads/`, outside the data root, for tests
  to drop into `inbox/`; profile `pa` has `garmin = true`;
- fake Genome report files, with invented headers, in two sample folders,
  one named with a first name, as Genome names them;
- planted identifiers in `private/identities.json`, in the PDFs, in file and
  folder names, and in an owner-typed note, so tests can check that no
  command prints them.

`serve --fixtures` and the tests build it; nothing reads real data.
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from diagnoser.config import Context, MachineConfig
from diagnoser.inventory import Inventory, sha256_file

OWNER = "Quillon Testperson"
OWNER_FORMER = "Quillon Oldsmere"
SPOUSE = "Averlyn Samplewood"
SSN = "923-45-6789"
MRN = "MRN-TEST-0417"
MRN_2 = "ZZ-88213"
PHONE = "555-0142"
ADDRESS = "1428 Larkspur Lane"
EMAIL = "quillon.testperson@example.com"
SPOUSE_EMAIL = "averlyn.samplewood@example.com"
PASSPORT = "ZXQ900417"
CLINIC = "Clínica Ñandú"  # stored on disk in NFD
OWNER_FOLDER = "Quillon Testperson Records"
CLINICIAN = "Dr. Thornwick Fakemore"  # who gave a dose or did a procedure: never kept
SPOUSE_FOLDER = "Averlyn Shared Labs"
HOUSEHOLD_FOLDER = "Testperson Samplewood household"
SPOUSE_FIRST = "Averlyn"  # Genome sample folders are named with first names
SHORTCUT_ID = "1FakeShortcutId0001"
# The Garmin export carries the account's user name in file names and fields, and device and profile IDs.
GARMIN_USER = "kestrelfox_trails"
GARMIN_DEVICE_ID = "3999017342"
GARMIN_PROFILE_ID = "88120456"

PLANTED = [
    OWNER,
    OWNER_FORMER,
    SPOUSE,
    SSN,
    MRN,
    MRN_2,
    PHONE,
    ADDRESS,
    EMAIL,
    SPOUSE_EMAIL,
    PASSPORT,
    CLINIC,
    unicodedata.normalize("NFD", CLINIC),
    OWNER_FOLDER,
    SPOUSE_FOLDER,
    HOUSEHOLD_FOLDER,
    SPOUSE_FIRST,
    SHORTCUT_ID,
    GARMIN_USER,
    GARMIN_DEVICE_ID,
    GARMIN_PROFILE_ID,
    "Testperson",
    "Samplewood",
    "Larkspur",
]

LAB_LINES = [
    "Hemoglobin A1c 5.4 % (4.0-5.6)",
    "LDL cholesterol 112 mg/dL (<100) H",
    "TSH 2.1 mIU/L (0.4-4.0)",
]
LAB_FOLLOW_UP = "Repeat lipid panel in 3 months"  # only the owner's 14 March 2025 report prints it

# A longer report, for the letterhead case: enough visible text on top of a
# full-page image to count as digital.
PANEL_LINES = [
    "Comprehensive metabolic panel",
    "AST 31 U/L (10-40)",
    "ALT 44 U/L (7-56)",
    "Alkaline phosphatase 82 U/L (44-147)",
    "Creatinine 0.98 mg/dL (0.74-1.35)",
    "Glucose, fasting 91 mg/dL (70-99)",
]

# key -> (raw root token, relative path, expected page kinds, expected problem).
# The inventory tests check every case; `None` page kinds means "not a document".
INVENTORY_CASES: dict[str, tuple[str, str, list[str] | None, str | None]] = {
    "digital": ("pa1", "2025-03-14 Lab results.pdf", ["digital"], None),
    "scan": ("pa1", "Scanned referral.pdf", ["scan"], None),
    "scan_text_layer": ("pa1", "Scanned labs with OCR.pdf", ["scan_with_text_layer"], None),
    "nfd": ("pa1", "Clínica Ñandú/Resultado análisis.pdf", ["digital"], None),
    "spouse": ("pb1", "Thyroid panel.pdf", ["digital"], None),
    "packet": ("pa1", f"{OWNER} packet.pdf", ["digital", "scan", "blank"], None),
    "letterhead": ("pa1", "Metabolic panel on letterhead.pdf", ["digital"], None),
    "ocr_under_image": ("pa1", "Fax with hidden OCR.pdf", ["scan_with_text_layer"], None),
    "duplicate": ("pa1", "copies/2025-03-14 Lab results (1).pdf", ["digital"], None),
    "photo": ("hh1", "Phone photo of lab slip.png", ["scan"], None),
    "joint": ("hh1", "Joint visit 2024.pdf", ["digital"], None),
    "encrypted": ("pa1", "Locked statement.pdf", [], "encrypted"),
    "corrupt": ("pa1", "Broken download.pdf", [], "unreadable"),
    "docx": ("pa1", "Visit notes.docx", [], None),  # a document with lines, so no pages
    "gdoc": ("pa1", "Portal link.gdoc", None, None),
}


@dataclass
class Fixture:
    base: Path
    ctx: Context
    cfg: MachineConfig
    planted: list[str] = field(default_factory=lambda: list(PLANTED))
    files: dict[str, Path] = field(default_factory=dict)

    @property
    def data_root(self) -> Path:
        return self.cfg.data_root


def _lab_text(name: str, mrn: str) -> str:
    return "\n".join([f"Patient: {name}", f"MRN: {mrn}", f"DOB on file. Phone {PHONE}", "", *LAB_LINES])


ZIP_TIME = (2026, 1, 1, 0, 0, 0)
_PDF_STRING = rb"(?:<[0-9A-Fa-f]*>|\((?:\\.|[^\\)])*\))"  # a hex string, or a literal one with escapes
_PDF_ID = re.compile(rb"(?s)/ID\[" + _PDF_STRING + _PDF_STRING + rb"\]")


def _zip_put(zf: zipfile.ZipFile, name: str, data) -> None:
    """`zf.writestr` with a fixed timestamp, so a rebuilt zip has the same bytes (and the same doc_id) in every process."""
    info = zipfile.ZipInfo(name, ZIP_TIME)
    info.compress_type = zf.compression
    info.external_attr = 0o600 << 16
    zf.writestr(info, data)


def _pin_pdf_id(path: Path) -> None:
    """MuPDF draws the trailer's /ID at random on each save, so the same page made in two processes has two doc_ids.
    Replace it (MuPDF writes it as hex or as a literal string, of any length) with 32 hex digits, twice, derived from
    the rest of the file; the trailer is after the cross-reference table, so no offset moves. An encrypted
    PDF is left alone: its key is made from the ID, and its salts and IVs are random in any case."""
    data = path.read_bytes()
    found = _PDF_ID.search(data)
    if path.suffix != ".pdf" or not found or b"/Encrypt" in data:
        return
    digest = hashlib.sha256(data[:found.start()] + data[found.end():]).hexdigest().upper().encode()
    first, second = digest[:32], digest[-32:]
    path.write_bytes(data[: found.start()] + b"/ID[<" + first + b"><" + second + b">]" + data[found.end():])


def _once(make):
    """`make(path, ...)` writes the file the first time; later calls with the same arguments repeat its bytes.

    The tests build the same fixtures hundreds of times, and drawing the PDFs was most of that time.
    """
    made: dict[tuple, bytes] = {}

    @functools.wraps(make)
    def write(path: Path, *args, **kwargs) -> None:
        key = (args, tuple(sorted(kwargs.items())))
        if key in made:
            path.write_bytes(made[key])
        else:
            make(path, *args, **kwargs)
            _pin_pdf_id(path)
            made[key] = path.read_bytes()

    return write


@_once
def _digital_pdf(path: Path, text: str) -> None:
    from diagnoser.pdflib import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=11)
    doc.save(path)
    doc.close()


def _page_image(text: str, dpi: int = 100):
    """A rendered A4 page of text, as a scanner would produce it."""
    from diagnoser.pdflib import pymupdf

    src = pymupdf.open()
    sp = src.new_page()
    sp.insert_text((72, 72), text, fontsize=11)
    pix = sp.get_pixmap(dpi=dpi)
    src.close()
    return pix


def _put_image(page, rect, pixmap) -> None:
    """`page.insert_image` with the image named `fzImg0`, `fzImg1`... on its page, as pymupdf did up to 2.2.

    From 2.3 the name holds the time, a random number and a counter for the whole process, so no two processes draw
    the same bytes. Its length varies too, so it is changed in the open document: the saved file's offsets then fit.
    """
    doc = page.parent
    before = {image[7] for image in page.get_images()}
    page.insert_image(rect, pixmap=pixmap)
    (drawn,) = {image[7] for image in page.get_images()} - before
    old, new = f"/{drawn} ", f"/fzImg{len(before)} "
    if old == new:
        return
    resources = int(doc.xref_get_key(page.xref, "Resources")[1].split()[0])
    doc.update_object(resources, doc.xref_object(resources).replace(old, new))
    for xref in page.get_contents():
        stream = doc.xref_stream(xref)
        if old.encode() in stream:
            doc.update_stream(xref, stream.replace(old.encode(), new.encode()), compress=False)


@_once
def _scan_pdf(path: Path, text: str, invisible_layer: bool) -> None:
    """A page that is only an image of text; optionally with an OCR-style invisible text layer."""
    from diagnoser.pdflib import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    _put_image(page, page.rect, _page_image(text))
    if invisible_layer:
        page.insert_text((72, 72), text, fontsize=11, render_mode=3)
    doc.save(path, deflate_images=True)
    doc.close()


@_once
def _packet_pdf(path: Path, text: str) -> None:
    """Three pages, as a clinic's export often is: a digital page, a scanned page, a blank page."""
    from diagnoser.pdflib import pymupdf

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), text, fontsize=11)
    _put_image(doc.new_page(), pymupdf.Rect(0, 0, 595, 842), _page_image(f"Scanned page\n{ADDRESS}"))
    doc.new_page()
    doc.save(path, deflate_images=True)
    doc.close()


@_once
def _letterhead_pdf(path: Path, text: str) -> None:
    """Visible text printed over a full-page background image: digital, not a scan."""
    from diagnoser.pdflib import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    _put_image(page, page.rect, _page_image("FAKE LETTERHEAD  ·  Example Diagnostics", dpi=50))
    page.insert_text((72, 140), text, fontsize=11)
    doc.save(path, deflate_images=True)
    doc.close()


@_once
def _ocr_under_image_pdf(path: Path, text: str) -> None:
    """OCR text drawn in the normal render mode, then hidden under the scan image."""
    from diagnoser.pdflib import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=11)
    _put_image(page, page.rect, _page_image(text))
    doc.save(path, deflate_images=True)
    doc.close()


@_once
def _photo(path: Path, text: str) -> None:
    _page_image(text).save(str(path))


@_once
def _encrypted_pdf(path: Path, text: str) -> None:
    from diagnoser.pdflib import pymupdf

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), text, fontsize=11)
    doc.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="fixture-user", owner_pw="fixture-owner")
    doc.close()


def _docx(path: Path, paragraphs: list[str], table: list[list[str]]) -> None:
    """A small Word file: a few paragraphs, then a table."""
    from xml.sax.saxutils import escape

    def p(text: str) -> str:
        return f"<w:p><w:r><w:t>{escape(text)}</w:t></w:r></w:p>"

    rows = "".join("<w:tr>" + "".join(f"<w:tc>{p(c)}</w:tc>" for c in row) + "</w:tr>" for row in table)
    office = "http://schemas.openxmlformats.org"
    parts = {
        "[Content_Types].xml": f'<Types xmlns="{office}/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        "_rels/.rels": f'<Relationships xmlns="{office}/package/2006/relationships"><Relationship Id="rId1" '
        f'Type="{office}/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/document.xml": f'<w:document xmlns:w="{office}/wordprocessingml/2006/main"><w:body>'
        f'{"".join(map(p, paragraphs))}<w:tbl>{rows}</w:tbl><w:sectPr/></w:body></w:document>',
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, xml in parts.items():
            z.writestr(zipfile.ZipInfo(name), xml)  # a ZipInfo's fixed date, so the same bytes each time


def fhir_bundle() -> dict:
    """A fake FHIR R4 collection bundle, shaped like a patient-access export.

    The HbA1c and LDL observations are the same draw as the digital PDF, for
    the de-duplication tests; CRP keeps a `<` comparator.
    """

    def obs(oid: str, loinc: str, display: str, quantity: dict, low=None, high=None, when="2025-03-14T08:10:00Z"):
        ref = {}
        if low is not None:
            ref["low"] = {"value": low, "unit": quantity["unit"]}
        if high is not None:
            ref["high"] = {"value": high, "unit": quantity["unit"]}
        return {
            "resourceType": "Observation",
            "id": oid,
            "status": "final",
            "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category", "code": "laboratory"}]}],
            "code": {"coding": [{"system": "http://loinc.org", "code": loinc, "display": display}], "text": display},
            "subject": {"reference": "Patient/pat-1"},
            "effectiveDateTime": when,
            "valueQuantity": quantity,
            **({"referenceRange": [ref]} if ref else {}),
        }

    resources = [
        {
            "resourceType": "Patient",
            "id": "pat-1",
            "identifier": [{"system": "urn:fake:mrn", "value": MRN}],
            "name": [{"text": OWNER}, {"text": OWNER_FORMER, "use": "old"}],
            "telecom": [{"system": "phone", "value": PHONE}, {"system": "email", "value": EMAIL}],
            "address": [{"text": ADDRESS}],
            "birthDate": "1979-04-17",
        },
        obs("obs-a1c", "4548-4", "Hemoglobin A1c", {"value": 5.4, "unit": "%", "system": "http://unitsofmeasure.org", "code": "%"}, 4.0, 5.6),
        obs("obs-ldl", "13457-7", "LDL cholesterol", {"value": 112, "unit": "mg/dL", "system": "http://unitsofmeasure.org", "code": "mg/dL"}, None, 100),
        obs("obs-crp", "1988-5", "C reactive protein", {"value": 0.5, "comparator": "<", "unit": "mg/L", "system": "http://unitsofmeasure.org", "code": "mg/L"}, None, 5.0),
        {
            "resourceType": "DiagnosticReport",
            "id": "rep-1",
            "status": "final",
            "code": {"text": "Lab panel"},
            "subject": {"reference": "Patient/pat-1"},
            "effectiveDateTime": "2025-03-14T08:10:00Z",
            "result": [{"reference": "Observation/obs-a1c"}, {"reference": "Observation/obs-ldl"}, {"reference": "Observation/obs-crp"}],
        },
        {
            "resourceType": "Condition",
            "id": "cond-1",
            "code": {"coding": [{"system": "http://hl7.org/fhir/sid/icd-10-cm", "code": "K99.60"}], "text": "Zindlewort syndrome"},
            "subject": {"reference": "Patient/pat-1"},
            "onsetDateTime": "2025-02",
        },
        {
            "resourceType": "MedicationStatement",
            "id": "med-1",
            "status": "completed",
            "medicationCodeableConcept": {"coding": [{"system": "http://www.nlm.nih.gov/research/umls/rxnorm", "code": "2551"}], "text": "ciprofloxacin 500 mg tablet"},
            "subject": {"reference": "Patient/pat-1"},
            "effectivePeriod": {"start": "2025-01-20", "end": "2025-01-27"},
        },
        {
            "resourceType": "AllergyIntolerance",
            "id": "alg-1",
            "code": {"text": "penicillin"},
            "patient": {"reference": "Patient/pat-1"},
            "reaction": [{"manifestation": [{"text": "hives"}]}],
        },
        {
            "resourceType": "Observation",
            "id": "obs-bp",
            "status": "final",
            "category": [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category", "code": "vital-signs"}]}],
            "code": {"coding": [{"system": "http://loinc.org", "code": "85354-9"}], "text": "Blood pressure"},
            "subject": {"reference": "Patient/pat-1"},
            "effectiveDateTime": "2025-03-14T08:00:00Z",
            "bodySite": {"text": "Left arm"},
            "component": [
                {"code": {"text": "Systolic blood pressure"}, "valueQuantity": {"value": 118, "unit": "mm[Hg]"}},
                {"code": {"text": "Diastolic blood pressure"}, "valueQuantity": {"value": 76, "unit": "mm[Hg]"}},
            ],
        },
        {
            "resourceType": "Immunization",
            "id": "imm-1",
            "status": "completed",
            "vaccineCode": {"coding": [{"system": "http://hl7.org/fhir/sid/cvx", "code": "115"}], "text": "Tdap"},
            "patient": {"reference": "Patient/pat-1"},
            "occurrenceDateTime": "2019",
            "lotNumber": "FAKE-LOT-1",
            "performer": [{"actor": {"display": CLINICIAN}}],
            "protocolApplied": [{"doseNumberPositiveInt": 1}],
        },
        {
            "resourceType": "Immunization",
            "id": "imm-2",
            "status": "not-done",
            "vaccineCode": {"text": "Influenza"},
            "patient": {"reference": "Patient/pat-1"},
            "occurrenceDateTime": "2024-10-01",
        },
        {
            "resourceType": "Procedure",
            "id": "proc-1",
            "status": "completed",
            "code": {"coding": [{"system": "http://www.ama-assn.org/go/cpt", "code": "45378"}], "text": "Colonoscopy"},
            "subject": {"reference": "Patient/pat-1"},
            "performedDateTime": "2022-05",
            "performer": [{"actor": {"display": CLINICIAN}}],
        },
        {
            "resourceType": "FamilyMemberHistory",
            "id": "fam-1",
            "status": "completed",
            "patient": {"reference": "Patient/pat-1"},
            "name": "Synthetica Relative",
            "bornDate": "1950-02-03",
            "relationship": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/v3-RoleCode", "code": "MTH", "display": "mother"}]},
            "condition": [{"code": {"text": "Type 2 diabetes"}, "onsetAge": {"value": 52, "unit": "years"}}],
        },
    ]
    survey = [{"coding": [{"system": "http://terminology.hl7.org/CodeSystem/observation-category", "code": "survey"}]}]
    who = {"status": "final", "subject": {"reference": "Patient/pat-1"}}
    resources += [
        {"resourceType": "Observation", "id": "phq-total", "category": survey, **who, "effectiveDateTime": "2025-03-14",
         "code": {"coding": [{"system": "http://loinc.org", "code": "44261-6"}], "text": "Patient Health Questionnaire 9 item (PHQ-9) total score"},
         "valueInteger": 6},
        {"resourceType": "Observation", "id": "phq-item", "category": survey, **who, "effectiveDateTime": "2025-03-14",
         "code": {"coding": [{"system": "http://loinc.org", "code": "44250-9"}], "text": "Little interest or pleasure in doing things"}, "valueInteger": 1},
        {"resourceType": "Observation", "id": "cult-1", **who, "effectiveDateTime": "2025-01-19", "specimen": {"display": "Urine"},
         "code": {"coding": [{"system": "http://loinc.org", "code": "630-4"}], "text": "Bacteria identified in Urine by Culture"},
         "valueCodeableConcept": {"text": "Escherichia coli"}, "hasMember": [{"reference": "Observation/susc-1"}]},
        {"resourceType": "Observation", "id": "susc-1", **who, "effectiveDateTime": "2025-01-19",
         "code": {"text": "Ciprofloxacin [Susceptibility] by Minimum inhibitory concentration (MIC)"},
         "valueQuantity": {"value": 0.25, "comparator": "<=", "unit": "ug/mL"}, "interpretation": [{"coding": [{"code": "S"}]}]},
        {"resourceType": "Observation", "id": "susc-2", **who, "effectiveDateTime": "2025-01-19",
         "code": {"text": "Ampicillin [Susceptibility]"}, "interpretation": [{"coding": [{"code": "R"}]}], "valueString": "Resistant"},
    ]
    return {"resourceType": "Bundle", "type": "collection", "entry": [{"fullUrl": f"urn:uuid:{r['id']}", "resource": r} for r in resources]}


def _takeout_zip(path: Path) -> None:
    """A Takeout-style zip with invented folder names; the real layout is a PLAN §9 fact."""
    with zipfile.ZipFile(path, "w") as zf:
        _zip_put(zf, "Takeout/Fake Health/Daily summaries/2025-03.csv", "date,steps,resting_heart_rate\n2025-03-14,8123,58\n")
        _zip_put(zf, "Takeout/Fake Health/Daily summaries/2025-04.csv", "date,steps,resting_heart_rate\n2025-04-01,9012,57\n")
        _zip_put(zf, "Takeout/Fake Health/Profile.json", json.dumps({"name": OWNER, "email": EMAIL, "height_cm": 180}))
        _zip_put(zf, "Takeout/Fake Health/Workouts/run-2025-03-15.tcx", "<TrainingCenterDatabase/>")
        _zip_put(zf, "__MACOSX/Takeout/._Profile.json", b"\x00\x05\x16\x07")


def _epoch_ms(iso_utc: str) -> int:
    from datetime import datetime, timezone

    return int(datetime.fromisoformat(iso_utc.replace("Z", "+00:00")).astimezone(timezone.utc).timestamp() * 1000)


def garmin_activity(activity_id: int, type_key: str, start_utc: str, *, tz_hours: float = 0, duration_s: float | None = None,
                    distance_m: float | None = None, load: float | None = None) -> dict:
    """One activity as the export's summarizedActivities holds it (garmin.py's shape): epoch-ms
    times, the local one written as if UTC, duration in ms, distance in cm. Identifying fields included."""
    gmt = _epoch_ms(start_utc)
    a = {
        "activityId": activity_id,
        "name": f"{ADDRESS} {type_key}",
        "activityType": type_key,
        "sportType": type_key.upper(),
        "startTimeGmt": gmt,
        "startTimeLocal": gmt + int(tz_hours * 3600 * 1000),
        "deviceId": int(GARMIN_DEVICE_ID),
        "userProfileId": int(GARMIN_PROFILE_ID),
        "startLatitude": 47.6062,
        "startLongitude": -122.3321,
        "avgHr": 141,
        "calories": 512.0,
    }
    if duration_s is not None:
        a |= {"duration": duration_s * 1000, "elapsedDuration": duration_s * 1000 + 60000, "movingDuration": duration_s * 1000 - 30000}
    if distance_m is not None:
        a["distance"] = distance_m * 100
    if load is not None:
        a["activityTrainingLoad"] = load
    return a


# Several weeks across a year end (2026 has 53 ISO weeks), two activity types, and an activity late on a
# Sunday local time that is already Monday, the next ISO week, in UTC.
GARMIN_ACTIVITIES = [
    garmin_activity(21000000001, "running", "2026-12-21T12:00:00Z", tz_hours=-5, duration_s=3000, distance_m=10000, load=120),
    garmin_activity(21000000002, "running", "2026-12-23T12:00:00Z", tz_hours=-5, duration_s=1600, distance_m=5000, load=60),
    garmin_activity(21000000003, "cycling", "2026-12-26T15:00:00Z", tz_hours=-5, duration_s=3600, distance_m=30000, load=90),
    garmin_activity(21000000004, "running", "2027-01-01T14:00:00Z", tz_hours=-5, duration_s=2500, distance_m=8000, load=100),
    garmin_activity(21000000005, "cycling", "2027-01-04T03:00:00Z", tz_hours=-5, duration_s=1800, distance_m=15000, load=50),
    garmin_activity(21000000006, "running", "2027-01-05T13:00:00Z", tz_hours=-5, duration_s=1800, distance_m=6000, load=70),
]
GARMIN_HRV = {f"2026-12-{d}": 40.0 + d - 20 for d in range(21, 28)}  # ms, one night each
# (calendarDate, timestamp, acute, chronic, ratio); 2026-12-23 has two entries and the later one counts.
GARMIN_LOAD = [
    ("2026-12-21", 1798000000000, 410.0, 380.0, 1.1),
    ("2026-12-23", 1798100000000, 400.0, 381.0, 1.0),
    ("2026-12-23", 1798190000000, 455.0, 382.0, 1.2),
    (_epoch_ms("2026-12-24T00:00:00Z"), 1798260000000, 470.0, 384.0, 1.2),
]


def garmin_export(path: Path, activities: list | None = None, *, hrv: bool = True, load: bool = True) -> Path:
    """A synthetic Garmin "Export Your Data" zip, in the layout garmin.py assumes, with the user name in
    file names and the profile files, as a real one has."""
    acts = GARMIN_ACTIVITIES if activities is None else activities
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        _zip_put(zf, f"DI_CONNECT/DI-Connect-Fitness/{GARMIN_USER}_0_summarizedActivities.json",
                    json.dumps([{"summarizedActivitiesExport": acts}]))
        _zip_put(zf, f"DI_CONNECT/DI-Connect-Fitness/{GARMIN_USER}_0_personalRecord.json",
                    json.dumps([{"personalRecords": [{"value": 1234.5, "typeId": 3}]}]))
        _zip_put(zf, "DI_CONNECT/DI-Connect-User/user_profile.json",
                    json.dumps({"userName": GARMIN_USER, "emailAddress": EMAIL, "firstName": OWNER.split()[0], "lastName": OWNER.split()[1]}))
        _zip_put(zf, f"DI_CONNECT/DI-Connect-Device/{GARMIN_USER}_devices.json",
                    json.dumps([{"deviceId": int(GARMIN_DEVICE_ID), "productName": "Fake Watch 900", "serialNumber": "FAKE0000"}]))
        if hrv:
            _zip_put(zf, f"DI_CONNECT/DI-Connect-Wellness/2026-12-21_2026-12-27_{GARMIN_PROFILE_ID}_healthStatusData.json", json.dumps([
                {"calendarDate": day, "userProfilePK": int(GARMIN_PROFILE_ID),
                 "metrics": [{"type": "HRV", "value": v, "status": "IN_RANGE"}, {"type": "HR", "value": 52.0}]}
                for day, v in GARMIN_HRV.items()
            ]))
        if load:
            _zip_put(zf, f"DI_CONNECT/DI-Connect-Metrics/MetricsAcuteTrainingLoad_20261221_20261227_{GARMIN_PROFILE_ID}.json", json.dumps([
                {"calendarDate": day, "timestamp": ts, "dailyTrainingLoadAcute": a, "dailyTrainingLoadChronic": c,
                 "dailyAcuteChronicWorkloadRatio": r, "acwrStatus": "OPTIMAL", "deviceId": int(GARMIN_DEVICE_ID)}
                for day, ts, a, c, r in GARMIN_LOAD
            ]))
        _zip_put(zf, "DI_CONNECT/DI-Connect-Uploaded-Files/UploadedFiles_0-_Part1.zip", bytes([0x50, 0x4B, 5, 6]) + bytes(18))
    return path


# The Genome repo's report formats (PLAN §5.1), read from its tracked source at commit 0a6070a
# in M1.0: file names and columns are real, every value is invented. Each sample's reports sit
# in `results/reports/<sample>/`, where <sample> is a first name.
GENOME_PGX_COLUMNS = ["gene", "diplotype", "phenotype", "tier", "drugs", "guidance", "source"]
GENOME_VARIANT_COLUMNS = [
    "chrom", "pos", "ref", "alt", "variant_id", "rsid", "gene", "all_genes", "acmg_sf", "acmg_sf_version", "moi",
    "gencc_diseases", "clinvar_id", "clinvar_category", "clnsig", "clnsigconf", "clnrevstat", "clinvar_stars", "genes",
    "gene_primary", "clndn", "mc", "rsid_clinvar", "gt", "zygosity", "filter", "qual", "dp", "gq", "ad_ref", "ad_alt",
    "ab", "mq", "qc_tier", "qc_notes",
]
GENOME_PRS_KEYS = ["sample", "reference_metadata", "ancestry", "scores"]
GENOME_CROSSCHECK_COLUMNS = [
    "gene", "card_diplotype", "card_phenotype", "pharmcat_diplotype", "pharmcat_phenotype", "pharmcat_activity_score",
    "pharmcat_missing_positions", "note", "status",
]
GENOME_ENRICHED_COLUMNS = [
    *GENOME_VARIANT_COLUMNS, "primary_bucket", "gnomad_af", "gnomad_popmax_af", "gnomad_popmax_pop", "gnomad_hom",
    "gnomad_source", "gnomad_status", "gene_name", "ensembl_id", "pLI", "LOEUF", "artifact_flag", "artifact_reason",
]
GENOME_MARKER_COLUMNS = ["category", "gene", "rsid", "locus", "status", "gt", "dp", "gq", "ab", "filter", "description"]
# `pct_<superpop>…` is a run of columns, one per reference superpopulation; two stand in for it here.
GENOME_PRS_COLUMNS = [
    "pgs_id", "trait", "category", "sex_scope", "n_total_pgs", "n_matched_1000g", "match_pct", "personal_nonref_snps",
    "raw_score", "ref_superpop", "z_score", "percentile", "risk_tier", "pct_EUR", "pct_AFR", "note",
]
_GENOME_VARIANT_ROW = [
    "chr10", "8123", "G", "A", "chr10:8123:G:A", "rs0000001", "CYP2C19", "CYP2C19", "False", "3.2", "AR", "",
    "900001", "RISK_OR_DRUG", "drug_response", "", "reviewed_by_expert_panel", "3", "['CYP2C19']", "CYP2C19",
    "Clopidogrel_response", "missense_variant", "rs0000001", "0/1", "het", "PASS", "99", "35", "99", "18", "17",
    "0.49", "60", "HIGH", "",
]


def _tsv(columns: list[str], *rows: list[str]) -> str:
    return "".join("\t".join(r) + "\n" for r in [columns, *rows])


GENOME_FAKE = {
    "pgx_medication_card.tsv": _tsv(
        GENOME_PGX_COLUMNS,
        ["CYP2C19", "*1/*2", "Intermediate metabolizer", "ACTIONABLE", "clopidogrel", "Consider an alternative antiplatelet.", ""],
        ["CYP2D6", "*1/*1", "Normal metabolizer", "NORMAL", "codeine, tramadol", "Standard dosing.", "BAM_CYRIUS"],
    ),
    "snp_indel_risk_or_drug.tsv": _tsv(GENOME_VARIANT_COLUMNS, _GENOME_VARIANT_ROW),
    "carrier_screening_plp_enriched.tsv": _tsv(
        GENOME_ENRICHED_COLUMNS,
        [*_GENOME_VARIANT_ROW, "risk_or_drug", "0.012", "0.031", "eas", "0", "fixture", "ok", "CYP2C19", "ENSG00000000001",
         "0.0", "1.4", "False", ""],
    ),
    "pharmcat_crosscheck.tsv": _tsv(
        GENOME_CROSSCHECK_COLUMNS,
        ["CYP2C19", "*1/*2", "Intermediate metabolizer", "*1/*2", "Intermediate Metabolizer", "", "0", "", "MATCH"],
    ),
    "targeted_markers.tsv": _tsv(
        GENOME_MARKER_COLUMNS,
        ["pgx", "CYP2C19", "rs0000002", "chr10:9001", "called", "0/0", "31", "99", "0.0", "PASS", "Invented marker"],
    ),
    "polygenic_risk_scores.tsv": _tsv(
        GENOME_PRS_COLUMNS,
        ["PGS000000", "LDL cholesterol", "lipids", "both", "100", "95", "95.0", "40", "0.12", "EUR", "0.31", "62",
         "average", "60", "64", ""],
    ),
    "polygenic_risk_scores.json": json.dumps({
        "sample": SPOUSE_FIRST,
        "reference_metadata": {"run_date": "2026-01-02", "clinvar_date": "2025-12-01", "gencc_date": "2025-12-01",
                               "acmg_sf_version": "3.2", "gencode_release": "v46"},
        "ancestry": {},
        "scores": [{"pgs_id": "PGS000000", "trait": "LDL cholesterol", "category": "lipids", "sex_scope": "both",
                    "z_score": 0.31, "percentile": 62, "risk_tier": "average"}],
    }),
    "pgx_medication_card.md": f"# Medication card for {SPOUSE_FIRST}\n",
}


def _junk(folder: Path, for_file: str | None = None) -> None:
    (folder / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1" + b"\x00" * 24)
    (folder / "Thumbs.db").write_bytes(b"\xd0\xcf\x11\xe0" + b"\x00" * 28)
    (folder / "desktop.ini").write_text("[.ShellClassInfo]\r\n", encoding="utf-8")
    if for_file:
        # An AppleDouble sidecar, as a Mac writes it next to a copied file.
        (folder / f"._{for_file}").write_bytes(b"\x00\x05\x16\x07\x00\x02\x00\x00" + b"\x00" * 24)


def build_fixtures(base: Path, *, machine_id: str = "desktop", portable: bool = False) -> Fixture:
    from diagnoser.datainit import init_root

    base = Path(base)
    repo, app_data, home = base / "repo", base / "appdata", base / "home"
    for p in (repo, app_data, home):
        p.mkdir(parents=True, exist_ok=True)
    ctx = Context(repo=repo, app_data=app_data, home=home)

    drive = home / "My Drive"
    data_root = drive / "Diagnoser"
    raw_pa = drive / OWNER_FOLDER
    raw_pb = base / "gdrive" / ".shortcut-targets-by-id" / SHORTCUT_ID / SPOUSE_FOLDER
    raw_hh = drive / HOUSEHOLD_FOLDER
    genome = base / "genome" / "results" / "reports"
    downloads = base / "downloads"
    for p in (raw_pa, raw_pb, raw_hh, genome, downloads):
        p.mkdir(parents=True, exist_ok=True)

    cfg = MachineConfig(
        machine_id=machine_id,
        portable=portable,
        data_root=data_root,
        genome_reports=genome,
        raw_roots={"pa1": raw_pa, "pb1": raw_pb, "hh1": raw_hh},
    )
    ctx.save(cfg)
    init_root(ctx, data_root)
    fx = Fixture(base=base, ctx=ctx, cfg=cfg)

    # ---- raw roots -------------------------------------------------------------
    owner_text = _lab_text(OWNER, MRN)
    files = {
        "digital": raw_pa / "2025-03-14 Lab results.pdf",
        "scan": raw_pa / "Scanned referral.pdf",
        "scan_text_layer": raw_pa / "Scanned labs with OCR.pdf",
    }
    _digital_pdf(files["digital"], f"{owner_text}\n\n{LAB_FOLLOW_UP}")
    _scan_pdf(files["scan"], f"Referral for {OWNER}\n{ADDRESS}", invisible_layer=False)
    _scan_pdf(files["scan_text_layer"], owner_text, invisible_layer=True)

    nfd_dir = raw_pa / unicodedata.normalize("NFD", CLINIC)
    nfd_dir.mkdir()
    files["nfd"] = nfd_dir / unicodedata.normalize("NFD", "Resultado análisis.pdf")
    _digital_pdf(files["nfd"], _lab_text(OWNER, MRN_2))
    _junk(raw_pa, for_file=files["digital"].name)
    _junk(nfd_dir, for_file=files["nfd"].name)

    files["spouse"] = raw_pb / "Thyroid panel.pdf"
    _digital_pdf(files["spouse"], _lab_text(SPOUSE, "MRN-TEST-0533"))
    _junk(raw_pb, for_file=files["spouse"].name)

    # The M1.0 inventory cases (INVENTORY_CASES).
    roots = {"pa1": raw_pa, "pb1": raw_pb, "hh1": raw_hh}
    for key in ("packet", "letterhead", "ocr_under_image", "duplicate", "photo", "joint", "encrypted", "corrupt", "docx", "gdoc"):
        token, rel, _kinds, _problem = INVENTORY_CASES[key]
        files[key] = roots[token] / rel
        files[key].parent.mkdir(parents=True, exist_ok=True)
    _packet_pdf(files["packet"], owner_text)
    _letterhead_pdf(files["letterhead"], "\n".join([f"Patient: {OWNER}", *PANEL_LINES]))
    _ocr_under_image_pdf(files["ocr_under_image"], owner_text)
    files["duplicate"].write_bytes(files["digital"].read_bytes())
    _photo(files["photo"], f"Lab slip for {SPOUSE}\nTSH 1.8 mIU/L")
    _digital_pdf(files["joint"], f"Joint visit\n{OWNER} and {SPOUSE}\nNo results.")
    _encrypted_pdf(files["encrypted"], f"Statement for {OWNER}")
    files["corrupt"].write_bytes(b"%PDF-1.7\n" + b"\x00 interrupted download " * 8)
    _docx(files["docx"], ["Visit notes", f"Patient: {OWNER}", "Home readings below."],
          [["Test", "Result", "Range"], ["TSH", "2.1 mIU/L", "0.4-4.0"]])
    files["gdoc"].write_text(json.dumps({"doc_id": "fake-gdoc-id", "email": EMAIL}), encoding="utf-8")
    (raw_pa / "upload.tmp").write_bytes(b"partial")
    _junk(raw_hh, for_file=files["photo"].name)

    # Genome reports: the existing sample plus a folder named with a first name.
    (genome / "sample01").mkdir()
    (genome / "sample01" / "report.md").write_text(f"# Report for {OWNER}\n", encoding="utf-8")
    (genome / SPOUSE_FIRST).mkdir()
    for name, text in GENOME_FAKE.items():
        (genome / SPOUSE_FIRST / name).write_text(text, encoding="utf-8")
    files["genome_tsv"] = genome / SPOUSE_FIRST / "pgx_medication_card.tsv"

    # Exports as they arrive, before the owner drops them into inbox/.
    files["fhir_bundle"] = downloads / "health-records.json"
    files["fhir_bundle"].write_text(json.dumps(fhir_bundle(), indent=2) + "\n", encoding="utf-8")
    files["takeout_zip"] = downloads / "takeout-fake.zip"
    _takeout_zip(files["takeout_zip"])
    files["garmin_zip"] = garmin_export(downloads / "garmin-export-fake.zip")

    # ---- data root -------------------------------------------------------------
    private = data_root / "private"
    (private / "profiles.toml").write_text(
        "\n".join(
            [
                "[profiles.pa]",
                f'display_name = "{OWNER}"',
                "birth_year = 1979",
                'sex = "male"',
                'raw_roots = ["pa1", "hh1"]',
                f'emails = ["{EMAIL}"]',
                'can_log_for = ["pa", "pb"]',
                "garmin = true",
                "",
                "[profiles.pb]",
                f'display_name = "{SPOUSE}"',
                "birth_year = 1981",
                'sex = "female"',
                'raw_roots = ["pb1", "hh1"]',
                f'emails = ["{SPOUSE_EMAIL}"]',
                'can_log_for = ["pb"]',
                f'genome_sample = "{SPOUSE_FIRST}"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    identities = {
        "version": 1,
        "profiles": {
            "pa": {
                "names": [OWNER, OWNER_FORMER],
                "identifiers": [SSN, MRN, MRN_2, PASSPORT],
                "phones": [PHONE],
                "addresses": [ADDRESS],
                "emails": [EMAIL],
            },
            "pb": {"names": [SPOUSE], "identifiers": ["MRN-TEST-0533"], "emails": [SPOUSE_EMAIL]},
        },
    }
    (private / "identities.json").write_text(json.dumps(identities, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    inv = Inventory()
    entries = {}
    for key, token, root in (
        ("digital", "pa1", raw_pa),
        ("scan", "pa1", raw_pa),
        ("scan_text_layer", "pa1", raw_pa),
        ("nfd", "pa1", raw_pa),
        ("spouse", "pb1", raw_pb),
    ):
        path = files[key]
        entries[key] = inv.add(token, path.relative_to(root).as_posix(), sha256_file(path))
        entries[key].author = "provider"
    (private / "inventory.json").write_text(inv.to_json(), encoding="utf-8")

    doc = entries["digital"].doc_id
    (data_root / "verified" / "pa").mkdir()
    verified = {
        "doc_id": doc,
        "source_kind": "digital",
        "doc_type": "lab_report",
        "doc_date": "2025-03-14",
        "pages": 1,
        "quality": "good",
        "revision": 1,
        "machine": machine_id,
        "extractor_version": "fixture",
        "verified_at": "2025-03-20T10:00:00Z",
        "lab_results": [
            {"page": 1, "collected_at": "2025-03-14", "analyte_raw": "Hemoglobin A1c", "value_raw": "5.4", "value_num": 5.4,
             "unit_raw": "%", "ref_low": 4.0, "ref_high": 5.6, "ref_text": "4.0-5.6"},
            {"page": 1, "collected_at": "2025-03-14", "analyte_raw": "LDL cholesterol", "value_raw": "112", "value_num": 112,
             "unit_raw": "mg/dL", "ref_high": 100, "ref_text": "<100", "flag": "H"},
            {"page": 1, "collected_at": "2025-03-14", "analyte_raw": "TSH", "value_raw": "2.1", "value_num": 2.1,
             "unit_raw": "mIU/L", "ref_low": 0.4, "ref_high": 4.0, "ref_text": "0.4-4.0"},
        ],
        "follow_ups": [{"page": 1, "text": LAB_FOLLOW_UP, "due_by": "2025-06-14"}],
    }
    (data_root / "verified" / "pa" / f"{doc}.json").write_text(json.dumps(verified, indent=2) + "\n", encoding="utf-8")
    (data_root / "staging" / "pa").mkdir()
    # An owner-typed note that names the spouse: a planted string in free text.
    (data_root / "staging" / "pa" / f"{entries['scan'].doc_id}.md").write_text(
        f"Owner note: referral discussed with {SPOUSE}; call {PHONE}.\n", encoding="utf-8"
    )

    month = data_root / "events" / "pa" / "2025-03"
    month.mkdir(parents=True)
    events = [
        {"id": "ev-0001", "ts": "2025-03-14T08:05:00Z", "kind": "symptom", "symptom": "headache", "severity": 3},
        {"id": "ev-0002", "ts": "2025-03-14T21:40:00Z", "kind": "note", "text": "slept badly"},
    ]
    (month / f"{machine_id}-2025-03-14.jsonl").write_text(
        "".join(json.dumps(e, sort_keys=True) + "\n" for e in events), encoding="utf-8"
    )
    (data_root / "mappings" / "loinc_map.json").write_text(json.dumps({"hemoglobin a1c": "4548-4", "ldl cholesterol": "13457-7", "tsh": "3016-3"}, indent=2) + "\n", encoding="utf-8")
    (data_root / "inbox" / "form_choices.json").write_text(json.dumps({"profiles": ["pa", "pb"]}) + "\n", encoding="utf-8")
    (data_root / "inbox" / "Diagnoser log (Responses).gsheet").write_text(
        json.dumps({"doc_id": "fake-sheet-id", "email": EMAIL}) + "\n", encoding="utf-8"
    )
    _junk(data_root / "private")
    _junk(data_root / "inbox")
    (data_root / "verified" / "pa" / f"._{doc}.json").write_bytes(b"\x00\x05\x16\x07" + b"\x00" * 28)

    fx.files = files | {"identities": private / "identities.json", "genome_report": genome / "sample01" / "report.md"}
    return fx


# What the review demo's fake transcriber "reads" from two digital fixtures. The
# letterhead panel comes back with AST and ALT swapped, so the review screen has a
# disagreement to show; the spouse's report comes back right.
_DEMO_PANEL = [
    {"page": 1, "analyte": "AST", "value": "44", "unit": "U/L", "ref_range": "10-40"},
    {"page": 1, "analyte": "ALT", "value": "31", "unit": "U/L", "ref_range": "7-56"},
    {"page": 1, "analyte": "Alkaline phosphatase", "value": "82", "unit": "U/L", "ref_range": "44-147"},
    {"page": 1, "analyte": "Creatinine", "value": "0.98", "unit": "mg/dL", "ref_range": "0.74-1.35"},
    {"page": 1, "analyte": "Glucose, fasting", "value": "91", "unit": "mg/dL", "ref_range": "70-99"},
]
_DEMO_LABS = [
    {"page": 1, "analyte": "Hemoglobin A1c", "value": "5.4", "unit": "%", "ref_range": "4.0-5.6"},
    {"page": 1, "analyte": "LDL cholesterol", "value": "112", "unit": "mg/dL", "ref_range": "<100", "flag": "H"},
    {"page": 1, "analyte": "TSH", "value": "2.1", "unit": "mIU/L", "ref_range": "0.4-4.0"},
]
DEMO_RECORDINGS = {
    "letterhead": {"doc_type": "lab_panel", "doc_date": "2025-03-14", "lab_results": _DEMO_PANEL},
    "spouse": {"doc_type": "lab_report", "doc_date": "2025-03-14", "lab_results": _DEMO_LABS,
               "med_mentions": [{"page": 1, "name_raw": "Examplestatin 20 mg", "dose_raw": "20 mg", "sig_raw": "once daily", "context": "med_list"}]},
}


class _NoWordsEngine:
    """A local OCR engine that reads nothing: the demo stages only digital PDFs, which never reach it."""

    name = "no-words"

    def version(self) -> str:
        return "0"

    def read(self, png) -> list:
        return []


def stage_review_demo(fx: Fixture) -> list[str]:
    """Stage the demo documents through a fake transcriber, as `extract` would. Returns their doc_ids."""
    from diagnoser import extract, sending
    from diagnoser.inventory import sha256_file
    from diagnoser.transcribe import FakeTranscriber

    replies = {sha256_file(fx.files[k]): v for k, v in DEMO_RECORDINGS.items()}
    ids = [sha256_file(fx.files[k])[:16] for k in DEMO_RECORDINGS]
    sending.set_authors(fx.data_root, dict.fromkeys(ids, "provider"))
    extract.run_extract(fx.cfg, FakeTranscriber(replies), ids, engine=_NoWordsEngine())
    return ids


# Earlier synthetic lab reports for profile `pa`, so the trend charts have a series to draw.
_DEMO_HISTORY = [
    ("d000000000000001", "2023-03-10", [("Hemoglobin A1c", "5.1", "%", "4.0-5.6", 4.0, 5.6), ("LDL cholesterol", "128", "mg/dL", "<100", None, 100.0),
                                        ("TSH", "1.8", "mIU/L", "0.4-4.0", 0.4, 4.0)]),
    ("d000000000000002", "2023-09-12", [("Hemoglobin A1c", "5.3", "%", "4.0-5.6", 4.0, 5.6), ("LDL cholesterol", "3.1", "mmol/L", "<2.6", None, 2.6)]),
    # Creatinine in serum, in urine and with no specimen recorded, with no code yet: the LOINC map page lists them apart.
    ("d000000000000004", "2023-12-05", [("Creatinine", "0.96", "mg/dL", "0.74-1.35", 0.74, 1.35, "Serum"), ("Creatinine", "118", "mg/dL", "", None, None, "Urine"),
                                        ("Creatinine", "0.99", "mg/dL", "0.74-1.35", 0.74, 1.35)]),
    ("d000000000000003", "2024-03-15", [("Hemoglobin A1c", "5.6", "%", "4.0-5.6", 4.0, 5.6), ("LDL cholesterol", "104", "mg/dL", "<100", None, 100.0),
                                        ("TSH", "2.4", "mIU/L", "0.4-4.0", 0.4, 4.0)]),
]


def write_demo_history(fx: Fixture) -> list[str]:
    """Write the earlier synthetic lab reports as verified documents; one carries an open follow-up."""
    folder = fx.data_root / "verified" / "pa"
    folder.mkdir(parents=True, exist_ok=True)
    for doc_id, day, labs in _DEMO_HISTORY:
        doc = {
            "doc_id": doc_id, "source_kind": "digital", "doc_type": "lab_report", "doc_date": day, "pages": 1,
            "revision": 1, "machine": "desktop", "verified_at": f"{day}T12:00:00Z",
            "lab_results": [
                {"page": 1, "collected_at": day, "analyte_raw": a, "value_raw": v, "value_num": float(v), "unit_raw": u, "ref_text": t}
                | ({"ref_low": lo} if lo is not None else {}) | ({"ref_high": hi} if hi is not None else {})
                | ({"specimen": specimen[0]} if specimen else {})
                for a, v, u, t, lo, hi, *specimen in labs
            ],
        }
        if doc_id.endswith("3"):
            doc["follow_ups"] = [{"page": 1, "text": "Repeat the lipid panel in six months.", "due_by": "2024-09-15"}]
        (folder / f"{doc_id}.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return [d for d, _, _ in _DEMO_HISTORY]


# Two DXA scans a year apart, whose second report repeats the first one's spine value, and a Bod Pod test between them:
# (doc_id, day, method, rows of (kind, name, site, value, unit[, its own day])).
_DEMO_SCANS = [
    ("d000000000000005", "2023-04-18", "Synthetic DXA scanner", [
        ("body_composition", "Total Body % Fat", "Total Body", "26.4", "%"), ("body_composition", "Fat Mass", "Total Body", "46.2", "lb"),
        ("body_composition", "Lean Mass", "Total Body", "121.9", "lb"), ("body_composition", "BMC", "Total Body", "6.1", "lb"),
        ("body_composition", "Est. VAT Mass", None, "512", "g"),
        ("bone_density", "BMD", "AP Spine L1-L4", "1.142", "g/cm\u00b2"), ("bone_density", "T-score", "AP Spine L1-L4", "-0.4", None),
        ("bone_density", "Z-score", "AP Spine L1-L4", "0.1", None)]),
    ("d000000000000006", "2023-10-02", "Bod Pod", [
        ("body_composition", "% Fat", None, "22.9", "%"), ("body_composition", "Fat Mass", None, "39.4", "lb"),
        ("body_composition", "Fat Free Mass", None, "132.7", "lb"), ("body_composition", "Body Weight", None, "172.1", "lb"),
        ("body_composition", "Estimated RMR", None, "1712", "kcal/day")]),
    ("d000000000000007", "2024-04-22", "Synthetic DXA scanner", [
        ("body_composition", "Total Body % Fat", "Total Body", "24.8", "%"), ("body_composition", "Fat Mass", "Total Body", "42.7", "lb"),
        ("body_composition", "Lean Mass", "Total Body", "123.5", "lb"), ("body_composition", "BMC", "Total Body", "6.1", "lb"),
        ("body_composition", "Est. VAT Mass", None, "468", "g"), ("body_composition", "Android/Gynoid Ratio", None, "0.94", None),
        ("bone_density", "BMD", "AP Spine L1-L4", "1.142", "g/cm\u00b2", "2023-04-18"),
        ("bone_density", "BMD", "AP Spine L1-L4", "1.151", "g/cm\u00b2"), ("bone_density", "T-score", "AP Spine L1-L4", "-0.3", None),
        ("bone_density", "Z-score", "AP Spine L1-L4", "0.2", None)]),
]


def _write_measured(fx: Fixture, doc_id: str, doc_type: str, day: str, measurements: list[dict], **more) -> None:
    folder = fx.data_root / "verified" / "pa"
    folder.mkdir(parents=True, exist_ok=True)
    doc = {
        "doc_id": doc_id, "source_kind": "digital", "doc_type": doc_type, "doc_date": day, "pages": 1,
        "revision": 1, "machine": "desktop", "verified_at": f"{day}T12:00:00Z", **more,
        "measurements": [{k: v for k, v in m.items() if v not in (None, "")} for m in measurements],
    }
    (folder / f"{doc_id}.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def write_demo_scans(fx: Fixture) -> list[str]:
    """Write synthetic body scan reports as verified documents: two DXA scans and a Bod Pod test."""
    for doc_id, day, method, rows in _DEMO_SCANS:
        _write_measured(fx, doc_id, "body_scan", day, [
            {"page": 1, "kind": kind, "name": name, "site": site, "value_raw": value, "value_num": float(value),
             "unit_raw": unit, "measured_at": own[0] if own else day, "method": method}
            for kind, name, site, value, unit, *own in rows])
    return [d for d, *_ in _DEMO_SCANS]


# Two gut microbiome reports of one lab, whose second prints the new phylum names, and one of another lab with another
# method. Every number is invented. (doc_id, day, lab, method, {heading: rows of (name, value, unit[, range[, flag]])}).
_DEMO_16S, _DEMO_SHOTGUN = ("Synthetic Gut Lab", "16S rRNA gene sequencing (V4)"), ("Fixture Metagenomics", "Shotgun metagenomic sequencing")
_DEMO_GENERA = [
    ("Bacteroides", "21.4", "18.9"), ("Faecalibacterium", "9.8", "11.2"), ("Blautia", "6.1", "5.4"), ("Roseburia", "4.4", "5.0"), ("Prevotella", "0.31", "0.42"),
    ("Bifidobacterium", "3.2", "4.1"), ("Akkermansia", "<0.01", "0.86"), ("Ruminococcus", "3.7", "3.5"), ("[Ruminococcus]", "1.1", "0.9"), ("Alistipes", "2.6", "2.2"),
    ("Parabacteroides", "1.9", "1.7"), ("Coprococcus", "1.4", "1.8"), ("Dorea", "1.2", "1.0"), ("Lachnospira", "0.95", "1.3"), ("Oscillospira", "1.6", "1.5"),
    ("Streptococcus", "0.44", "0.38"), ("Lactobacillus", "not detected", "0.05"), ("Veillonella", "0.12", "0.09"), ("Sutterella", "0.7", "0.8"), ("Escherichia/Shigella", "0.21", "0.17"),
]
_DEMO_MICROBIOME = [
    ("d00000000000000a", "2023-06-12", *_DEMO_16S, {
        "Diversity": [("Shannon Index", "3.12", None, "2.80 - 4.20"), ("Simpson Index", "0.91", None), ("Observed Species", "187", None, "150 - 320")],
        "Phylum": [("Firmicutes", "52.3", "%"), ("Bacteroidetes", "31.0", "%"), ("Actinobacteria", "4.8", "%"), ("Proteobacteria", "3.9", "%"), ("Verrucomicrobia", "<0.01", "%")],
        "Genus": [(name, first, "%") for name, first, _ in _DEMO_GENERA],
        "Balance scores": [("Firmicutes/Bacteroidetes Ratio", "1.69", None, "0.60 - 2.50")]}),
    ("d00000000000000b", "2024-02-05", *_DEMO_SHOTGUN, {
        "Alpha diversity": [("Shannon Index", "4.46", None), ("Species Richness", "268", None)],
        "Species": [("Faecalibacterium prausnitzii", "7.31", "%"), ("Akkermansia muciniphila", "1.02", "%"), ("Bacteroides uniformis", "5.88", "%")]}),
    ("d00000000000000c", "2024-06-17", *_DEMO_16S, {
        "Diversity": [("Shannon Index", "3.35", None, "2.80 - 4.20"), ("Simpson Index", "0.93", None), ("Observed Species", "204", None, "150 - 320")],
        "Phylum": [("Bacillota", "50.1", "%"), ("Bacteroidota", "28.4", "%"), ("Actinomycetota", "5.6", "%"), ("Pseudomonadota", "3.3", "%"), ("Verrucomicrobiota", "0.86", "%")],
        "Genus": [(name, second, "%") for name, _, second in _DEMO_GENERA],
        "Balance scores": [("Bacillota/Bacteroidota Ratio", "1.76", None, "0.60 - 2.50")]}),
]


def write_demo_microbiome(fx: Fixture) -> list[str]:
    """Write three synthetic gut microbiome reports as verified documents; the last also holds two ordinary stool tests."""
    from diagnoser.checks import measured_fields

    for doc_id, day, lab, method, groups in _DEMO_MICROBIOME:
        tests = [("Calprotectin", "22", "ug/g", "<50", None, 50.0), ("Stool pH", "6.7", None, "6.0-7.2", 6.0, 7.2)] if doc_id.endswith("c") else []
        _write_measured(fx, doc_id, "microbiome_report", day, [
            {"page": 1, "kind": "microbiome", "name": name, "section": heading, "unit_raw": unit, "measured_at": day, "method": method}
            | measured_fields(value, more[0] if more else None)
            for heading, rows in groups.items() for name, value, unit, *more in rows
        ], facility=lab, lab_results=[
            {"page": 1, "analyte_raw": name, "value_raw": value, "value_num": float(value), "ref_text": ref, "collected_at": day, "specimen": "Stool"}
            | ({"unit_raw": unit} if unit else {}) | ({"ref_low": lo} if lo is not None else {}) | {"ref_high": hi}
            for name, value, unit, ref, lo, hi in tests])
    return [d for d, *_ in _DEMO_MICROBIOME]


def write_demo_visit(fx: Fixture) -> list[str]:
    """Write a synthetic visit note with vital signs, home readings, vaccinations, procedures and family history, one of each not done."""
    day, doc_id = "2024-05-20", "d00000000000000d"

    def pressure(high: str, low: str, **more) -> list[dict]:
        return [{"page": 1, "kind": "vital_sign", "name": f"Blood pressure, {half}", "value_raw": v, "value_num": float(v), "unit_raw": "mmHg"} | more
                for half, v in (("systolic", high), ("diastolic", low))]

    _write_measured(fx, doc_id, "visit_note", day, [
        *pressure("124", "79", measured_at=day, setting="clinic", site="Left arm", position="seated"),
        *pressure("118", "74", measured_at=day, setting="home", method="Synthetic arm cuff"),
        {"page": 1, "kind": "vital_sign", "name": "Pulse", "value_raw": "64", "value_num": 64.0, "unit_raw": "bpm", "measured_at": day, "setting": "clinic"},
    ], immunizations=[
        {"page": 1, "vaccine": "Tdap", "status": "given", "given_at": "2019"},
        {"page": 1, "vaccine": "Influenza", "status": "given", "given_at": "2023-10-11", "manufacturer": "Synthetic Biologics", "site": "Left deltoid"},
        {"page": 1, "vaccine": "Hepatitis B", "status": "not_given"},
    ], procedures=[
        {"page": 1, "name": "Appendectomy", "status": "done", "done_at": "2004"},
        {"page": 1, "name": "Skin biopsy", "status": "done", "done_at": "2024-02-08", "site": "back", "specimen": "Skin, back, punch biopsy",
         "diagnosis": "Benign zindle naevus.", "margin": "Clear"},
        {"page": 1, "name": "Colonoscopy", "status": "planned"},
    ], follow_ups=[{"page": 1, "text": "Colonoscopy next year.", "due_by": "2025-05-20"}], family_history=[
        {"page": 1, "relation": "mother", "condition": "Zindle's thyroiditis", "status": "present", "onset_age": "52"},
        {"page": 1, "relation": "maternal grandfather", "condition": "Heart attack", "status": "present", "death_age": "71"},
        {"page": 1, "relation": "family", "condition": "Colon cancer", "status": "absent"},
    ])
    return [doc_id]


# Two synthetic lung function tests, a year apart, with an ECG, a hearing test and the less common tests. Every number is invented.
# (doc_id, document type, day, method, kind, rows of (name, site, section, value, unit[, range])).
_DEMO_TESTS = [
    ("d00000000000000e", "other", "2023-03-14", "Synthetic spirometer", "lung_test", [
        ("FEV1", None, "pre-bronchodilator", "3.02", "L", "2.60 - 4.10"), ("FEV1", None, "post-bronchodilator", "3.31", "L"),
        ("FEV1", None, "% predicted", "88", "%"), ("FVC", None, "pre-bronchodilator", "4.05", "L")]),
    ("d00000000000000f", "other", "2024-03-19", "Synthetic spirometer", "lung_test", [
        ("FEV1", None, "pre-bronchodilator", "3.10", "L", "2.60 - 4.10"), ("FEV1", None, "post-bronchodilator", "3.29", "L"),
        ("FEV1", None, "% predicted", "91", "%"), ("FVC", None, "pre-bronchodilator", "4.11", "L")]),
    ("d000000000000010", "other", "2024-04-02", None, "heart_test", [
        ("PR interval", None, None, "156", "ms", "120 - 200"), ("QTc (Bazett)", None, None, "412", "ms"), ("Ejection fraction", None, None, "55-60", "%")]),
    ("d000000000000011", "other", "2024-04-23", "Pure tone audiometry", "hearing_test", [
        (f"{hz} Hz", ear, "air conduction", value, "dB HL")
        for ear, values in (("right ear", ("10", "10", "15", "20")), ("left ear", ("10", "15", "15", "25")))
        for hz, value in zip((500, 1000, 2000, 4000), values, strict=True)]),
    # The less common tests: words and grades as printed, a skin test's controls, and a breath test's time points.
    ("d000000000000016", "other", "2023-05-09", "Routine EEG", "eeg_test", [
        ("Posterior dominant rhythm", "occipital", "awake", "9.5", "Hz"), ("Amplitude", "occipital", "awake", "40", "uV"),
        ("Photic response", None, "photic stimulation", "symmetric", None)]),
    ("d000000000000017", "other", "2023-06-13", "Skin prick test", "allergy_skin_test", [
        ("Histamine", None, "prick, wheal, control", "6", "mm"), ("Saline", None, "prick, wheal, control", "0", "mm"),
        ("Zindle grass", None, "prick, wheal", "7", "mm"), ("Zindle grass", None, "prick, flare", "18", "mm"), ("Cat hair", None, "prick", "2+", None),
        ("Dust mite", None, "prick", "negative", None)]),
    ("d000000000000018", "other", "2023-09-19", "Urodynamics", "bladder_test", [
        ("Qmax", None, "free flow", "18.2", "mL/s"), ("Post-void residual", None, "free flow", "35", "mL"),
        ("Maximum cystometric capacity", None, "filling", "420", "mL"), ("Pdet at Qmax", None, "voiding", "38", "cmH2O")]),
    ("d000000000000019", "other", "2023-11-07", "Gastric emptying scintigraphy", "gut_test", [
        ("Percent retained", None, "solid meal, 1 h", "71", "%", "30 - 90"), ("Percent retained", None, "solid meal, 2 h", "44", "%", "0 - 60"),
        ("Percent retained", None, "solid meal, 4 h", "6", "%", "0 - 10")]),
    ("d00000000000001a", "other", "2024-01-16", "Hydrogen and methane breath test", "gut_test", [
        (gas, None, f"lactulose, {at} min", value, "ppm") for gas, values in (("Hydrogen", ("4", "9", "31")), ("Methane", ("2", "2", "3")))
        for at, value in zip((0, 60, 120), values, strict=True)]),
    ("d00000000000001b", "other", "2024-02-20", "Caloric test", "balance_test", [
        ("Unilateral weakness", "right ear", None, "12", "%", "0 - 25"), ("Directional preponderance", "left", None, "8", "%")]),
]
# What a test's report concludes: a scan's goes whole with the imaging studies, any other's with the notes.
_DEMO_CONCLUSIONS = {
    "d000000000000016": {"notes": [{"page": 1, "section": "Impression", "text": "Synthetic normal awake EEG."}]},
    "d000000000000019": {"imaging_studies": [{"page": 1, "modality": "Gastric emptying scintigraphy", "region": "stomach", "impression": "Synthetic gastric emptying within the printed range."}]},
    "d00000000000001b": {"notes": [{"page": 1, "section": "Interpretation", "text": "Synthetic caloric responses, no conclusion drawn."}]},
}


def write_demo_tests(fx: Fixture) -> list[str]:
    """Write synthetic lung, heart, hearing and less common tests as verified documents."""
    from diagnoser.checks import measured_fields

    for doc_id, doc_type, day, method, kind, rows in _DEMO_TESTS:
        _write_measured(fx, doc_id, doc_type, day, [
            {"page": 1, "kind": kind, "name": name, "site": site, "section": section, "unit_raw": unit, "measured_at": day, "method": method}
            | measured_fields(value, more[0] if more else None)
            for name, site, section, value, unit, *more in rows], **_DEMO_CONCLUSIONS.get(doc_id, {}))
    return [d for d, *_ in _DEMO_TESTS]


def write_demo_scores_and_cultures(fx: Fixture) -> list[str]:
    """Write three synthetic visits with questionnaire scores, one printing no maximum, and a culture report with two organisms."""
    visits = [
        ("d000000000000012", "2023-09-05", [("PHQ-9", None, "11", "27", "Moderate"), ("GAD-7", None, "8", "21", None)]),
        ("d000000000000013", "2024-02-06", [("PHQ-9", None, "7", "27", None), ("GAD-7", None, "5", "21", None), ("Oswestry Disability Index", None, "22%", None, None)]),
        ("d000000000000014", "2024-08-13", [("PHQ-9", None, "4", "27", None), ("AUDIT-C", None, "2", None, None)]),
    ]
    for doc_id, day, rows in visits:
        _write_measured(fx, doc_id, "visit_note", day, [], questionnaires=[
            {k: v for k, v in {"page": 1, "instrument": name, "subscale": part, "answered_at": day, "score_raw": score, "score_num": float(score.rstrip("%")),
                               "score_max": top, "severity": said}.items() if v is not None}
            for name, part, score, top, said in rows])
    day, doc_id, sample = "2024-06-03", "d000000000000015", {"page": 1, "specimen": "Urine, clean catch", "collected_at": "2024-06-03"}
    _write_measured(fx, doc_id, "lab_report", day, [], cultures=[
        sample | {"test": "Urine culture", "organism": "Escherichia coli", "growth": ">100,000 CFU/mL"},
        sample | {"test": "Urine culture", "organism": "Enterococcus faecalis", "growth": "10,000-50,000 CFU/mL"},
    ], susceptibilities=[
        sample | {"organism": organism, "antibiotic": name, "comparator": sign, "value_raw": (sign or "") + value, "value_num": float(value), "unit_raw": "ug/mL",
                  "result": call, "method": "MIC"}
        for organism, tests in (
            ("Escherichia coli", [("Ampicillin", ">=", "32", "R"), ("Ciprofloxacin", "<=", "0.25", "S"), ("Nitrofurantoin", "<=", "16", "S")]),
            ("Enterococcus faecalis", [("Ampicillin", "<=", "2", "S"), ("Nitrofurantoin", "<=", "16", "S"), ("Vancomycin", None, "1", "S")]))
        for name, sign, value, call in tests])
    return [d for d, *_ in visits] + [doc_id]


DEMO_NOTE = "Clinic letter with results.md"
_DEMO_NOTE_TEXT = """# Synthetic Clinic, results letter

Date: 2024-10-05

| Test | Result | Range |
|---|---|---|
| TSH | 2.2 mIU/L | 0.4-4.0 |
| LDL cholesterol | 101 mg/dL | <100 |

Repeat the lipid panel in six months.
"""


def write_demo_note(fx: Fixture) -> str:
    """A text report taken in as a local note and verified, so the page offers "Read results from this". Returns its doc_id."""
    from diagnoser import extract, inventory, review, sending

    path = fx.cfg.raw_roots["pa1"] / DEMO_NOTE
    path.write_text(_DEMO_NOTE_TEXT, encoding="utf-8", newline="\n")
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    doc_id = inventory.sha256_file(path)[:16]
    sending.set_authors(fx.data_root, {doc_id: "provider"})
    extract.run_extract(fx.cfg, None, [doc_id], text_as_note=True)
    review.verify(fx.data_root, "pa", doc_id, {"doc_type": "letter", "doc_date": "2024-10-05", "authored_by": "provider"},
                  "desktop", now="2024-10-06T09:00:00Z")
    return doc_id


DEMO_JOURNAL = "My own notes.md"
_DEMO_JOURNAL_TEXT = """# How I've been

Tingling in both feet since March 2024, worse at night. A walk eases it.
Asthma, diagnosed at the clinic in 2012.
I wonder if it's glimmer syndrome. My sister thinks I should try lumen drops.
The clinic checked for zindlewort deficiency and ruled it out: the level was normal.
Maybe allergic to walnuts, my mouth itched once.
"""
_DEMO_JOURNAL_ROWS = {
    "doc_type": "other", "doc_date": "2024-11-02",
    "conditions": [{"line": 4, "label": "Asthma", "onset": "2012"}],
    "allergies": [{"line": 7, "substance": "walnuts", "reaction": "mouth itched", "certainty": "suspected"}],
    "symptoms": [{"line": 3, "title": "tingling in both feet", "body_site": "feet", "onset": "March 2024", "course": "worse at night", "relief": "a walk",
                  "status": "active"}],
    "ideas": [{"line": 5, "kind": "cause", "label": "glimmer syndrome", "raised_by": "self"},
              {"line": 5, "kind": "treatment", "label": "lumen drops", "raised_by": "other_person"},
              {"line": 6, "kind": "cause", "label": "zindlewort deficiency", "raised_by": "clinician", "ruled_out_by": "clinician", "detail": "the level was normal"}],
}


DEMO_OLD_NOTE = "Moving house 2019.md"
_DEMO_OLD_NOTE_TEXT = """# Moving house

The right zindle ached from May 2019, after carrying boxes. Resting it helped.
It was gone by August 2019.
"""
_DEMO_OLD_NOTE_ROWS = {
    "doc_type": "other", "doc_date": "2019-09-01",
    "symptoms": [{"line": 3, "line_end": 4, "title": "aching right zindle", "body_site": "right zindle", "onset": "May 2019", "ended": "August 2019",
                  "triggers": "carrying boxes", "relief": "resting it", "status": "resolved"}],
}


def write_demo_old_note(fx: Fixture) -> str:
    """An older note of the same person, read and verified: a symptom that is over and in no issue yet. Returns the doc_id."""
    from diagnoser import review

    doc_id = _read_own_note(fx, DEMO_OLD_NOTE, _DEMO_OLD_NOTE_TEXT, _DEMO_OLD_NOTE_ROWS)
    review.verify(fx.data_root, "pa", doc_id, {"doc_type": "other", "doc_date": "2019-09-01", "authored_by": "self"}, "desktop", now="2024-10-06T09:05:00Z")
    return doc_id


def stage_demo_journal(fx: Fixture) -> str:
    """The made-up person's own notes, read and waiting on Review: symptoms, a diagnosis to confirm, and ideas kept apart. Returns the doc_id."""
    return _read_own_note(fx, DEMO_JOURNAL, _DEMO_JOURNAL_TEXT, _DEMO_JOURNAL_ROWS)


def _read_own_note(fx: Fixture, name: str, text: str, rows: dict) -> str:
    """A text by the person themself, previewed, approved and read by the stand-in model."""
    import dataclasses

    from diagnoser import extract, inventory, sending, setup_page
    from diagnoser.transcribe import FakeTranscriber

    path = fx.cfg.raw_roots["pa1"] / name
    path.write_text(text, encoding="utf-8", newline="\n")
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    sha = inventory.sha256_file(path)
    entry = inventory.Inventory.load(fx.data_root / "private" / "inventory.json").entries[sha[:16]]
    shown = sending.outgoing(path, dataclasses.replace(entry, author="self"), setup_page.personal_masker(fx.data_root))
    sending.decide(fx.data_root, sha[:16], inventory.SEND, shown.mark, "self")
    extract.run_extract(fx.cfg, FakeTranscriber({sha: rows}), [sha[:16]], engine=_NoWordsEngine())
    return sha[:16]


def write_demo_brief(fx: Fixture, profile: str, day: str) -> Path:
    """A stand-in for a rendered brief: two synthetic pages where `brief render` saves its PDF (no Edge needed)."""
    from diagnoser.pdflib import pymupdf

    from diagnoser import brief

    path = brief.export_dir(fx.data_root, profile, day) / brief.PDF
    path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as doc:
        for text in (f"Synthetic brief, profile {profile}, {day}", "Synthetic cited page A1"):
            doc.new_page(width=612, height=792).insert_text((72, 72), text, fontsize=16)
        path.write_bytes(doc.tobytes())
    return path


def demo_fixtures(base: Path) -> Fixture:
    """The fixtures as `serve --fixtures` shows them: inventoried, the exports dropped into inbox/,
    three documents staged for the review screen (one the person's own notes), a verified local note to read results from, an old note with a symptom, earlier lab reports, body scans, gut microbiome reports and other tests for the trends,
    an issue with check-ins and Garmin weeks (fixtures_tracking.py), a rendered brief, a PubMed search and a recorded
    differential on that issue (fixtures_differential.py), and the cache built."""
    import shutil

    fx = build_fixtures(base)
    for key in ("fhir_bundle", "takeout_zip"):
        shutil.copy2(fx.files[key], fx.data_root / "inbox" / fx.files[key].name)
    write_demo_note(fx)  # it takes the inventory too
    write_demo_old_note(fx)
    stage_review_demo(fx)
    stage_demo_journal(fx)
    write_demo_history(fx)
    write_demo_scans(fx)
    write_demo_microbiome(fx)
    write_demo_visit(fx)
    write_demo_tests(fx)
    write_demo_scores_and_cultures(fx)
    write_demo_brief(fx, "pa", "2024-07-01")
    from diagnoser.fixtures_tracking import write_demo_tracking
    from diagnoser.rebuild import run_rebuild

    write_demo_tracking(fx)

    run_rebuild(fx.ctx, fx.cfg)
    from diagnoser.fixtures_differential import write_demo_differential

    write_demo_differential(fx)  # it reads the cache, so the cache is built again to hold the run
    run_rebuild(fx.ctx, fx.cfg)
    return fx
