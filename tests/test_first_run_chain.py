"""A first-run rehearsal: the owner's CLI chain end to end, on the synthetic fixtures (PLAN §6, DX plan RUN-12).

`extract` has no `--fixtures` flag and no environment seam, by design, so the chain runs through `cli.main` with the
module's own seams replaced by fakes: `make_transcriber` (replays recorded replies by file hash) and the three
reference clients `import --refs` builds (`rxnav_client`, `label_client`, `dsld_client`). Sockets are blocked.

Steps, as `docs/setup-windows.md` gives them: inventory, extract, verify (the page's own `review_save.verify`, as the
review screen posts it), the medication and issue entries the page writes as events, rebuild, `import --refs`, rebuild
again, `brief render` and an encrypted backup. Each step's output is checked for counts only.
"""

import socket
import sqlite3
from contextlib import closing

import pymupdf
import pytest
from conftest import confirm_settings

from diagnoser import brief, cli, events, issues, regimen, review_queue, review_save, review_screen, review_words
from diagnoser.backup import decrypt_listing
from diagnoser.inventory import sha256_file
from diagnoser.transcribe import FakeTranscriber

LABS = [
    {"page": 1, "analyte": "Hemoglobin A1c", "value": "5.4", "unit": "%", "ref_range": "4.0-5.6"},
    {"page": 1, "analyte": "LDL cholesterol", "value": "112", "unit": "mg/dL", "ref_range": "<100", "flag": "H"},
    {"page": 1, "analyte": "TSH", "value": "2.1", "unit": "mIU/L", "ref_range": "0.4-4.0"},
]
PANEL = [
    {"page": 1, "analyte": "AST", "value": "31", "unit": "U/L", "ref_range": "10-40"},
    {"page": 1, "analyte": "ALT", "value": "44", "unit": "U/L", "ref_range": "7-56"},
]
RECORDINGS = {
    "digital": {"doc_type": "lab_report", "doc_date": "2025-03-14", "lab_results": LABS},
    "nfd": {"doc_type": "lab_report", "doc_date": "2025-03-14", "lab_results": LABS},
    "spouse": {"doc_type": "lab_report", "doc_date": "2025-03-14", "lab_results": LABS},
    "letterhead": {"doc_type": "lab_panel", "doc_date": "2025-03-14", "lab_results": PANEL},
}

RX_ITEM, SUPPLEMENT_ITEM = "it-00000000000000a1", "it-00000000000000a2"
ISSUE = "is-00aa11bb"


class FakeRxNav:
    """RxNav as the chain meets it: every name is its own ingredient. It keeps the names it was asked."""

    def __init__(self):
        self.asked = []

    def ingredients(self, name):
        self.asked.append(name)
        return [{"rxcui": "9990001", "name": name.strip().lower()}]


class FakeLabels:
    def __init__(self):
        self.asked = []

    def label(self, ingredient):
        self.asked.append(ingredient)
        return {"boxed_warning": ["Synthetic boxed warning."], "drug_interactions": ["Synthetic interaction text."]}


class FakeDSLD:
    def __init__(self):
        self.asked = []

    def ingredient(self, name):
        self.asked.append(name)
        return {"groupId": "900", "groupName": name.strip().title(), "category": ["mineral"], "synonyms": [name.strip().title()],
                "factsheets": [], "nutrientInfo": []}


@pytest.fixture
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("the first-run chain opened a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


def _fake_pdf(html_path, pdf_path, edge=None, timeout=None):
    """Stands in for headless Edge: a one-page PDF."""
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "brief", fontsize=11)
    doc.save(pdf_path)
    doc.close()


def _put(fx, kind, ts, **fields):
    events.append(fx.data_root, "pa", "desktop", events.new(kind, ts, **fields))


def _form(model):
    form = {f: model["doc"][f] for f in review_words.DOC_FIELDS}
    for lab in model["labs"]:
        form |= {f"lab-{lab['i']}-{f}": v for f, v in lab["values"].items()}
    return form


def test_the_first_run_chain_from_inventory_to_backup(fx, run, monkeypatch, no_network, tmp_path):
    import pyrage

    secret = pyrage.x25519.Identity.generate()
    cfg = fx.ctx.load()
    cfg.backup_recipients = [str(secret.to_public())]
    fx.ctx.save(cfg)
    confirm_settings(fx)
    everything = lambda out, err: (out + err).lower()  # noqa: E731

    verified = lambda profile: len([p for p in (fx.data_root / "verified" / profile).glob("*.json") if not p.name.startswith("._")])  # noqa: E731
    before = verified("pa"), verified("pb")  # the fixtures start with some verified documents

    expected_labs = {sha256_file(fx.files[k])[:16]: len(v["lab_results"]) for k, v in RECORDINGS.items()}

    # 1. Count and classify the files, then transcribe them all with a fake Gemini.
    code, out, err = run(fx.ctx, "inventory")
    assert code == 0, err
    fake = FakeTranscriber({sha256_file(fx.files[k]): v for k, v in RECORDINGS.items()}, model="fake")
    monkeypatch.setattr(cli, "make_transcriber", lambda: fake)
    code, out, err = run(fx.ctx, "extract", "--all")
    assert code == 0, err
    assert "Staged 3 document(s)" in out
    for planted in fx.planted:
        assert planted.lower() not in everything(out, err)

    # 2. Verify what was read, one screen at a time, as the review page posts it.
    queue = review_queue.queue(fx.data_root)
    assert len(queue) == 3
    for profile, doc in queue:
        review_save.verify(fx.data_root, profile, doc, _form(review_screen.screen(fx.data_root, profile, doc)), "desktop")
    assert review_queue.queue(fx.data_root) == []
    assert (verified("pa") - before[0], verified("pb") - before[1]) == (2, 1)

    # 3. The medication, issue and check-in entries the page writes as events.
    _put(fx, regimen.ADDED, "2026-01-01T09:00:00Z", item_id=RX_ITEM, name="Fakeprofen", item_kind="rx", ingredients=["Fakeprofen"])
    _put(fx, regimen.STARTED, "2026-01-01T09:00:01Z", item_id=RX_ITEM, date="2026-01-05", precision="day", dose_amount=1)
    _put(fx, regimen.ADDED, "2026-01-01T09:00:02Z", item_id=SUPPLEMENT_ITEM, name="Examplium", item_kind="supplement", ingredients=["Examplium"])
    _put(fx, regimen.STARTED, "2026-01-01T09:00:03Z", item_id=SUPPLEMENT_ITEM, date="2026-01-05", precision="day", dose_amount=5)
    _put(fx, regimen.CONFIRMED, "2026-01-01T09:00:04Z", date="2026-01-01", items=[])
    _put(fx, issues.REPORTED, "2026-01-02T09:00:00Z", issue_id=ISSUE, issue="Left zindle pain", body_site="left zindle", onset="2025-12-01")
    _put(fx, issues.CHECKIN, "2026-01-03T09:00:00Z", issue_id=ISSUE, severity=5, character="burning")

    # 4. Build the cache, then look up the names with fake reference clients.
    code, out, err = run(fx.ctx, "rebuild")
    assert code == 0, err
    rx, lab, dsld = FakeRxNav(), FakeLabels(), FakeDSLD()
    monkeypatch.setattr(cli, "rxnav_client", lambda: rx)
    monkeypatch.setattr(cli, "label_client", lambda: lab)
    monkeypatch.setattr(cli, "dsld_client", lambda: dsld)
    code, out, err = run(fx.ctx, "import", "--refs")
    assert code == 0, err
    assert "RxNorm:" in out and "Labels:" in out and "Supplements:" in out
    assert rx.asked and lab.asked and dsld.asked
    assert {n.lower() for n in dsld.asked} == {"examplium"}  # only supplements go to DSLD
    assert "fakeprofen" not in everything(out, err) and "examplium" not in everything(out, err)
    code, out, err = run(fx.ctx, "rebuild")
    assert code == 0, err
    with closing(sqlite3.connect(fx.ctx.cache_db)) as conn:
        count = lambda sql, *args: conn.execute(sql, args).fetchone()[0]  # noqa: E731
        for _profile, doc in queue:  # every verified document's lab rows are in the cache
            assert count("SELECT COUNT(*) FROM lab_results WHERE doc_id = ?", doc) == expected_labs[doc]
        assert count("SELECT COUNT(*) FROM regimen_items WHERE item_id IN (?, ?)", RX_ITEM, SUPPLEMENT_ITEM) == 2
        assert count("SELECT COUNT(*) FROM issues WHERE issue_id = ?", ISSUE) == 1
        assert count("SELECT COUNT(*) FROM issue_checkins WHERE issue_id = ?", ISSUE) == 1
        rxcuis = conn.execute("SELECT rxcui_ingredients FROM regimen_items WHERE item_id = ?", (RX_ITEM,)).fetchone()[0]
        assert "9990001" in rxcuis  # the looked-up RxCUI came back into the cache
    assert len(list((fx.data_root / "refcache").rglob("*.json"))) >= 3  # RxNorm, label and DSLD replies are kept

    # 5. The brief for the owner's profile is a PDF in exports/. Headless Edge is the one tool the chain can't assume.
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    code, out, err = run(fx.ctx, "brief", "render", "pa")
    assert code == 0, err
    pdfs = list((fx.data_root / "exports" / "pa").glob("*-brief/brief.pdf"))
    assert len(pdfs) == 1 and pdfs[0].read_bytes().startswith(b"%PDF")
    assert "Saved to <data root>" in out
    assert "zindle" not in everything(out, err)
    page = (pdfs[0].parent / "brief.html").read_text(encoding="utf-8")
    # The page the PDF is made from holds the medication, the supplement and the flagged lab (the brief lists abnormal labs only).
    assert "Fakeprofen" in page and "Examplium" in page and "LDL cholesterol" in page
    assert (pdfs[0].parent / "brief.json").exists()

    # 6. An encrypted backup on another disk, readable with the secret half of the key.
    dest = tmp_path / "usb"
    dest.mkdir()
    code, out, err = run(fx.ctx, "backup", str(dest))
    assert code == 0, err
    archives = list(dest.iterdir())
    assert len(archives) == 1 and archives[0].name.endswith(".tar.age")
    names = decrypt_listing(archives[0], str(secret))
    assert "manifest.json" in names
    for profile, doc in queue:
        assert f"data/verified/{profile}/{doc}.json" in names
