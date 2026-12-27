"""`diagnoser extract` on scans (PLAN §6 M1.3, §7 Extraction).

The transcriber is the recorded fake; the local engine is a fake that returns
the words a correct OCR of the lab lines would, at 300 dpi pixel positions.
One test runs the real RapidOCR on a synthetic scan, offline.
"""

import json
from dataclasses import dataclass, field

import pytest
from test_extract import LABS, _doc_id, _reply, _staged, efx, no_network  # noqa: F401  (fixtures)

from diagnoser import extract, ocr
from diagnoser.fixtures import ADDRESS, LAB_LINES, OWNER, SPOUSE
from diagnoser.inventory import sha256_file
from diagnoser.ocr import Word
from diagnoser.transcribe import FakeTranscriber


def ocr_words(lines=LAB_LINES, conf=0.95, replace=None):
    """Words laid out as a 300 dpi page of the given lines, one row per line."""
    words = []
    for i, line in enumerate(lines):
        x, y = 300.0, 300.0 + 60 * i
        for tok in line.split():
            tok = (replace or {}).get(tok, tok)
            w = 25.0 * len(tok)
            words.append(Word(tok, conf, (x, y, x + w, y + 40)))
            x += w + 25
    return words


@dataclass
class FakeEngine:
    words: list = field(default_factory=ocr_words)
    name: str = "fake-ocr"
    calls: int = 0
    last: bytes = b""

    def version(self) -> str:
        return "0"

    def read(self, png):
        assert isinstance(png, bytes) and png[:8] == b"\x89PNG\r\n\x1a\n"  # an image in memory, never a file
        self.calls += 1
        self.last = png
        return list(self.words)


class TwoReadings(FakeTranscriber):
    """Replays one reply for the first pass and another for the second."""

    def __init__(self, replies, second):
        super().__init__(replies)
        self.second = second

    def transcribe(self, request):
        if request.hint:
            self.calls.append(request)
            return json.loads(json.dumps(self.second))
        return super().transcribe(request)


def _fake(fx, key, reply=None):
    return FakeTranscriber({sha256_file(fx.files[key]): reply or _reply(LABS)})


def test_a_scan_with_a_text_layer_goes_down_the_scan_path(efx):
    fake, engine = _fake(efx, "scan_text_layer"), FakeEngine()
    rep = extract.run_extract(efx.cfg, fake, [_doc_id(efx, "scan_text_layer")], engine=engine)
    assert (rep.staged, rep.poor_pages, rep.skipped) == (1, 0, {})
    (req,) = fake.calls
    assert [(p.page, p.text_layer) for p in req.pages] == [(1, None)]  # the scanner's hidden OCR isn't sent
    assert engine.calls == 1
    s = _staged(efx, "scan_text_layer")
    assert s["checks"] == [] and s["poor_pages"] == [] and s["ocr_engine"] == "fake-ocr 0"
    assert s["record"]["source_kind"] == "scan_with_text_layer" and s["record"]["quality"] == "good"
    assert [r["value_num"] for r in s["record"]["lab_results"]] == [5.4, 112, 2.1]


def test_scans_render_at_200_dpi_for_the_transcriber_and_300_dpi_grey_for_the_engine(efx):
    import pymupdf

    fake, engine = _fake(efx, "scan_text_layer"), FakeEngine()
    extract.run_extract(efx.cfg, fake, [_doc_id(efx, "scan_text_layer")], engine=engine)
    sent, read = pymupdf.Pixmap(fake.calls[0].pages[0].image), pymupdf.Pixmap(engine.last)
    a4_width = 595  # points
    assert abs(sent.width - a4_width * extract.SCAN_DPI / 72) <= 1 and extract.SCAN_DPI == 200
    assert abs(read.width - a4_width * 300 / 72) <= 1 and read.n == 1  # grey, one channel


def test_an_image_document_goes_down_the_scan_path(efx):
    from diagnoser import inventory

    inv = inventory.Inventory.load_or_empty(efx.data_root / "private" / "inventory.json")
    doc = _doc_id(efx, "photo")
    inv.entries[doc].profile = "pb"  # the owner assigns the household photo on the page...
    inventory.write(efx.cfg, inv)
    inventory.decide_pictures(efx.data_root, {doc: "document"})  # ...and says it is a document
    inv = inventory.Inventory.load(efx.data_root / "private" / "inventory.json")
    inventory.write(efx.cfg, inv)
    labs = [{"page": 1, "analyte": "TSH", "value": "1.8", "unit": "mIU/L"}]
    engine = FakeEngine(ocr_words(["TSH 1.8 mIU/L"]))
    rep = extract.run_extract(efx.cfg, _fake(efx, "photo", _reply(labs)), [doc], engine=engine)
    assert rep.staged == 1, rep.problems
    s = _staged(efx, "photo", "pb")
    assert s["record"]["source_kind"] == "scan" and s["checks"] == [] and engine.calls == 1


def test_golden_ocr_text_under_the_scan_image(efx):
    """Text drawn under a full-page image is a scan: the hidden text isn't sent, and the engine reads the picture."""
    fake, engine = _fake(efx, "ocr_under_image"), FakeEngine()
    rep = extract.run_extract(efx.cfg, fake, [_doc_id(efx, "ocr_under_image")], engine=engine)
    assert (rep.staged, rep.poor_pages, rep.skipped) == (1, 0, {})
    (req,) = fake.calls
    assert [(p.page, p.text_layer) for p in req.pages] == [(1, None)] and engine.calls == 1
    s = _staged(efx, "ocr_under_image")
    assert s["record"]["source_kind"] == "scan_with_text_layer" and s["checks"] == []
    assert [r["value_num"] for r in s["record"]["lab_results"]] == [5.4, 112, 2.1]


def test_golden_scanned_referral_without_results(efx):
    reply = _reply([], doc_type="referral", notes=[{"page": 1, "section": "body", "text": f"Referral for {OWNER}, {ADDRESS}"}])
    engine = FakeEngine(ocr_words([f"Referral for {OWNER}", ADDRESS]))
    rep = extract.run_extract(efx.cfg, _fake(efx, "scan", reply), [_doc_id(efx, "scan")], engine=engine)
    assert (rep.staged, rep.lab_rows, rep.poor_pages, rep.skipped) == (1, 0, 0, {})
    s = _staged(efx, "scan")
    assert s["record"]["source_kind"] == "scan" and s["record"]["doc_type"] == "referral" and s["checks"] == []
    assert s["record"].get("lab_results", []) == [] and len(s["record"]["notes"]) == 1
    assert OWNER not in json.dumps(s["record"]) and ADDRESS not in json.dumps(s["record"])


def test_golden_joint_visit_waits_for_a_profile_then_goes_to_that_one_alone(efx):
    from diagnoser import inventory

    doc = _doc_id(efx, "joint")
    fake = _fake(efx, "joint", _reply([], doc_type="visit", notes=[{"page": 1, "section": "body", "text": f"{OWNER} and {SPOUSE}. No results."}]))
    assert extract.run_extract(efx.cfg, fake, [doc]).skipped == {"no profile yet; assign it on the page": 1}
    assert inventory.assign_profiles(efx.data_root, {doc: "pb"}) == 1
    rep = extract.run_extract(efx.cfg, fake, [doc])
    assert (rep.staged, rep.lab_rows) == (1, 0), rep.problems
    s = _staged(efx, "joint", "pb")
    assert s["profile"] == "pb" and s["record"]["source_kind"] == "digital" and s["checks"] == []
    assert OWNER not in json.dumps(s["record"]) and SPOUSE not in json.dumps(s["record"])
    assert not (efx.data_root / "staging" / "pa" / f"{doc}.json").exists()


def test_the_engines_disagreeing_is_marked_and_the_page_read_twice(efx):
    fake = _fake(efx, "scan_text_layer")
    engine = FakeEngine(ocr_words(replace={"5.4": "5.9"}))  # the local engine reads A1c differently
    rep = extract.run_extract(efx.cfg, fake, [_doc_id(efx, "scan_text_layer")], engine=engine)
    assert rep.poor_pages == 1
    s = _staged(efx, "scan_text_layer")
    assert {"table": "lab_results", "index": 0, "page": 1, "kind": "engines_disagree"} in s["checks"]
    assert s["record"]["quality"] == "poor" and s["poor_pages"] == [1]
    first, second = fake.calls
    assert first.hint is None and second.hint == extract.SECOND_PASS_HINT
    assert first.media_resolution is None and second.media_resolution == "MEDIA_RESOLUTION_ULTRA_HIGH"
    assert [p.page for p in second.pages] == [1]
    assert s["transcripts"]["second"]["pages"] == [1]
    assert s["transcripts"]["second"]["media_resolution"] == "MEDIA_RESOLUTION_ULTRA_HIGH"
    assert "media_resolution" not in s["transcripts"]["main"]
    assert not any(c["kind"] == "passes_disagree" for c in s["checks"])  # both passes read 5.4


def test_a_medicine_or_allergy_the_two_passes_read_differently_is_marked(efx):
    sha = sha256_file(efx.files["scan_text_layer"])
    med = {"page": 1, "name_raw": "Metformin 500 mg", "sig_raw": "twice daily", "context": "med_list"}
    allergy = {"page": 1, "substance": "Penicillin", "reaction": "rash"}
    same = {"page": 1, "name_raw": "metformin  500 MG", "sig_raw": "Twice daily", "context": "med_list"}  # spaces and case don't count
    first = _reply(LABS, med_mentions=[med, med | {"name_raw": "Ramipril 5 mg"}], allergies=[allergy, allergy | {"substance": "Latex"}])
    second = _reply(LABS, med_mentions=[same, med | {"name_raw": "Ramipril 5 mg", "sig_raw": "once daily"}], allergies=[allergy | {"reaction": "hives"}])
    extract.run_extract(efx.cfg, TwoReadings({sha: first}, second), [_doc_id(efx, "scan_text_layer")], engine=FakeEngine(ocr_words(conf=0.5)))
    marked = {(c["table"], c["index"]) for c in _staged(efx, "scan_text_layer")["checks"] if c["kind"] == "passes_disagree"}
    assert {("med_mentions", 1), ("allergies", 0), ("allergies", 1)} <= marked and ("med_mentions", 0) not in marked


def test_a_row_the_two_passes_read_differently_is_marked(efx):
    sha = sha256_file(efx.files["scan_text_layer"])
    second = _reply([LABS[0] | {"value": "5.9"}, LABS[1]])  # A1c read differently, TSH left out
    fake = TwoReadings({sha: _reply(LABS)}, second)
    engine = FakeEngine(ocr_words(conf=0.5))  # a faint page: poor on confidence alone
    extract.run_extract(efx.cfg, fake, [_doc_id(efx, "scan_text_layer")], engine=engine)
    s = _staged(efx, "scan_text_layer")
    kinds = {(c["index"], c["kind"]) for c in s["checks"]}
    assert kinds == {(0, "passes_disagree"), (2, "passes_disagree")}
    assert s["record"]["lab_results"][0]["value_raw"] == "5.4"  # the first pass stays the record; review decides


def test_a_page_the_engine_barely_reads_is_poor(efx):
    fake = _fake(efx, "scan_text_layer")
    extract.run_extract(efx.cfg, fake, [_doc_id(efx, "scan_text_layer")], engine=FakeEngine([]))
    s = _staged(efx, "scan_text_layer")
    assert s["poor_pages"] == [1] and len(fake.calls) == 2
    assert {c["kind"] for c in s["checks"]} == {"page_has_no_words"}


def test_both_passes_come_from_the_cache_the_second_time(efx):
    fake = _fake(efx, "scan_text_layer")
    doc = _doc_id(efx, "scan_text_layer")
    engine = FakeEngine(ocr_words(conf=0.5))
    extract.run_extract(efx.cfg, fake, [doc], engine=engine)
    rep = extract.run_extract(efx.cfg, fake, [doc], engine=engine)
    assert (len(fake.calls), rep.cached, rep.poor_pages) == (2, 1, 1)


def test_a_changed_second_pass_resolution_reads_that_pass_again(efx, monkeypatch):
    fake = _fake(efx, "scan_text_layer")
    doc = _doc_id(efx, "scan_text_layer")
    engine = FakeEngine(ocr_words(conf=0.5))
    extract.run_extract(efx.cfg, fake, [doc], engine=engine)
    monkeypatch.setattr(extract, "SECOND_PASS_RESOLUTION", "MEDIA_RESOLUTION_HIGH")
    rep = extract.run_extract(efx.cfg, fake, [doc], engine=engine)
    assert (len(fake.calls), rep.cached) == (3, 1)  # the first pass from the cache, the second read again
    assert fake.calls[-1].media_resolution == "MEDIA_RESOLUTION_HIGH"
    assert _staged(efx, "scan_text_layer")["transcripts"]["second"]["media_resolution"] == "MEDIA_RESOLUTION_HIGH"


def test_a_packet_reads_its_digital_page_by_text_layer_and_its_scan_by_engine(efx):
    fake, engine = _fake(efx, "packet"), FakeEngine()
    rep = extract.run_extract(efx.cfg, fake, [_doc_id(efx, "packet")], engine=engine)
    assert rep.staged == 1, rep.problems
    (req,) = fake.calls
    assert [p.page for p in req.pages] == [1, 2]  # the blank third page isn't sent
    assert req.pages[0].text_layer and req.pages[1].text_layer is None
    assert engine.calls == 1
    s = _staged(efx, "packet")
    assert s["record"]["source_kind"] == "mixed" and s["record"]["pages"] == 3 and s["checks"] == []


def test_the_summary_counts_poor_pages_without_values(efx):
    engine = FakeEngine(ocr_words(conf=0.5))
    rep = extract.run_extract(efx.cfg, _fake(efx, "scan_text_layer"), [_doc_id(efx, "scan_text_layer")], engine=engine)
    lines = extract.summary(rep)
    assert "  1 poor scan page(s) extracted twice." in lines
    text = "\n".join(lines)
    for s in ["5.4", "Hemoglobin", OWNER]:
        assert s not in text


def test_the_local_engine_runs_offline(efx):
    class Phoning(FakeEngine):
        def read(self, png):
            import socket

            socket.create_connection(("example.invalid", 443))

    with pytest.raises(ocr.NetworkBlocked):
        extract.read_pages(efx.files["scan"], ["scan"], Phoning())


@pytest.mark.skipif(ocr.RapidOCREngine.installed() is None, reason="RapidOCR not installed")
@pytest.mark.slow
def test_rapidocr_confirms_a_correct_transcription_of_a_synthetic_scan(efx):
    fake = _fake(efx, "scan_text_layer")
    rep = extract.run_extract(efx.cfg, fake, [_doc_id(efx, "scan_text_layer")], engine=ocr.RapidOCREngine())
    assert rep.staged == 1, rep.problems
    s = _staged(efx, "scan_text_layer")
    assert s["ocr_engine"].startswith("rapidocr ")
    assert not [c for c in s["checks"] if c["kind"] in ("engines_disagree", "value_from_other_row")], s["checks"]
