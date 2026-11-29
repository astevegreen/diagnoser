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
- planted identifiers in `private/identities.json`, in the PDFs and in an
  owner-typed note, so tests can check that no command prints them.

`serve --fixtures` and the tests build it; nothing reads real data.
"""

from __future__ import annotations

import json
import unicodedata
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
SPOUSE_FOLDER = "Averlyn Shared Labs"
SHORTCUT_ID = "1FakeShortcutId0001"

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
    SHORTCUT_ID,
    "Testperson",
    "Samplewood",
    "Larkspur",
]

LAB_LINES = [
    "Hemoglobin A1c 5.4 % (4.0-5.6)",
    "LDL cholesterol 112 mg/dL (<100)",
    "TSH 2.1 mIU/L (0.4-4.0)",
]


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


def _digital_pdf(path: Path, text: str) -> None:
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=11)
    doc.save(path)
    doc.close()


def _scan_pdf(path: Path, text: str, invisible_layer: bool) -> None:
    """A page that is only an image of text; optionally with an OCR-style invisible text layer."""
    import pymupdf

    src = pymupdf.open()
    sp = src.new_page()
    sp.insert_text((72, 72), text, fontsize=11)
    pix = sp.get_pixmap(dpi=100)
    src.close()

    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(page.rect, pixmap=pix)
    if invisible_layer:
        page.insert_text((72, 72), text, fontsize=11, render_mode=3)
    doc.save(path)
    doc.close()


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
    genome = base / "genome" / "results" / "reports"
    for p in (raw_pa, raw_pb, genome):
        p.mkdir(parents=True, exist_ok=True)

    cfg = MachineConfig(
        machine_id=machine_id,
        portable=portable,
        data_root=data_root,
        genome_reports=genome,
        raw_roots={"pa1": raw_pa, "pb1": raw_pb},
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
    _digital_pdf(files["digital"], owner_text)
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
    (genome / "sample01").mkdir()
    (genome / "sample01" / "report.md").write_text(f"# Report for {OWNER}\n", encoding="utf-8")

    # ---- data root -------------------------------------------------------------
    private = data_root / "private"
    (private / "profiles.toml").write_text(
        "\n".join(
            [
                "[profiles.pa]",
                f'display_name = "{OWNER}"',
                "birth_year = 1979",
                'sex = "male"',
                'raw_roots = ["pa1"]',
                f'emails = ["{EMAIL}"]',
                'can_log_for = ["pa", "pb"]',
                "",
                "[profiles.pb]",
                f'display_name = "{SPOUSE}"',
                "birth_year = 1981",
                'sex = "female"',
                'raw_roots = ["pb1"]',
                f'emails = ["{SPOUSE_EMAIL}"]',
                'can_log_for = ["pb"]',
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
    (private / "inventory.json").write_text(inv.to_json(), encoding="utf-8")

    doc = entries["digital"].doc_id
    (data_root / "verified" / "pa").mkdir()
    verified = {
        "doc_id": doc,
        "source_kind": "pdf_digital",
        "doc_type": "lab_report",
        "doc_date": "2025-03-14",
        "pages": 1,
        "revision": 1,
        "machine": machine_id,
        "extractor_version": "fixture",
        "results": [
            {"test": "hba1c", "value": 5.4, "unit": "%", "ref_low": 4.0, "ref_high": 5.6},
            {"test": "ldl", "value": 112, "unit": "mg/dL", "ref_high": 100},
        ],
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
    (data_root / "mappings" / "loinc_map.json").write_text(json.dumps({"hba1c": "4548-4", "ldl": "13457-7"}, indent=2) + "\n", encoding="utf-8")
    (data_root / "inbox" / "form_choices.json").write_text(json.dumps({"profiles": ["pa", "pb"]}) + "\n", encoding="utf-8")
    (data_root / "inbox" / "Diagnoser log (Responses).gsheet").write_text(
        json.dumps({"doc_id": "fake-sheet-id", "email": EMAIL}) + "\n", encoding="utf-8"
    )
    _junk(data_root / "private")
    _junk(data_root / "inbox")
    (data_root / "verified" / "pa" / f"._{doc}.json").write_bytes(b"\x00\x05\x16\x07" + b"\x00" * 28)

    fx.files = files | {"identities": private / "identities.json", "genome_report": genome / "sample01" / "report.md"}
    return fx
