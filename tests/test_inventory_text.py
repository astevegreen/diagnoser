"""Machine-readable records in the inventory (PLAN §6.4, step S1; §7 "Machine-readable records").

Tables (`.csv`, `.tsv`) and text (`.md`, `.markdown`, `.txt`) in a raw root become
documents with lines instead of pages. Word files and web pages do too, through
their converters (tests/test_doclines.py). Every fixture here is written by the test: no record-shaped
file is committed.
"""

import json
import shutil

import pytest
from fastapi.testclient import TestClient

from diagnoser import extract, inventory
from diagnoser.fixtures import _docx
from diagnoser.inventory import Inventory, kinds_brief, scan, summary_lines, totals, write
from diagnoser.pages import CLASSIFIER_VERSION, classify_file, sniff
from diagnoser.textfile import count_lines, decode
from diagnoser.transcribe import Transcriber

TABLE = "test,result,unit\nA1c,5.4,%\nTSH,2.1,mIU/L\n"
NOTE = "# Visit\n\nA1c on 2025-03-14 was 5.4%.\n"

# file name in raw root pa1 -> bytes
FILES = {
    "lab export.csv": TABLE.encode("utf-8"),
    "lab export.tsv": TABLE.replace(",", "\t").encode("utf-8"),
    "visit note.md": NOTE.encode("utf-8"),
    "visit note 2.markdown": NOTE.replace("5.4", "5.6").encode("utf-8"),
    "plain note.txt": b"line one\r\nline two\r\n",
    "portal page.html": b"<html><body><p>A1c 5.4</p></body></html>",
    "portal page 2.htm": b"<html><body><p>TSH 2.1</p></body></html>",
    "binary export.csv": b"\x01\x02\x00\x00\x00binary\x00\x00 not a table",
}

EXPECTED = {  # name -> (kind, format, lines)
    "lab export.csv": ("tabular", "csv", 3),
    "lab export.tsv": ("tabular", "tsv", 3),
    "visit note.md": ("text", "md", 3),
    "visit note 2.markdown": ("text", "markdown", 3),
    "plain note.txt": ("text", "txt", 2),
    "portal page.html": ("text", "html", 1),
    "portal page 2.htm": ("text", "htm", 1),
    "binary export.csv": ("other", "csv", None),
}


@pytest.fixture
def tfx(fx, tmp_path):
    base = fx.cfg.raw_roots["pa1"] / "exports"
    base.mkdir()
    for name, data in FILES.items():
        (base / name).write_bytes(data)
    _docx(base / "letter.docx", ["A letter"], [["TSH", "2.1"]])
    return fx


def _scan(fx):
    rep = scan(fx.cfg)
    write(fx.cfg, rep.inventory)
    return rep


def _at(rep, name):
    e = rep.inventory.lookup("pa1", f"exports/{name}")
    assert e is not None, name
    return e


# ---- kinds and formats ---------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_tables_and_text_become_documents(tfx, name):
    rep = _scan(tfx)
    e = _at(rep, name)
    kind, fmt, lines = EXPECTED[name]
    assert (e.kind, e.format, e.lines) == (kind, fmt, lines)
    assert e.classifier == CLASSIFIER_VERSION and e.problem is None
    assert e.pages is None and e.page_kinds == []
    if kind == "other":
        assert not e.is_document and e.source_kind is None
    else:
        assert e.is_document and e.source_kind == kind


def test_a_word_file_is_a_document_with_lines(tfx):
    e = _at(_scan(tfx), "letter.docx")
    assert (e.kind, e.format, e.source_kind, e.lines, e.pages) == ("text", "docx", "text", 2, None)


def test_a_pdf_named_csv_is_still_a_pdf(fx, tmp_path):
    fake = tmp_path / "really a pdf.csv"
    shutil.copy(fx.files["digital"], fake)
    assert sniff(fake) == ("pdf", "pdf")


def test_lines_survive_a_save_and_reload(tfx):
    _scan(tfx)
    inv = Inventory.load(tfx.data_root / "private" / "inventory.json")
    e = inv.lookup("pa1", "exports/lab export.csv")
    assert e.lines == 3 and e.source_kind == "tabular"
    raw = json.loads((tfx.data_root / "private" / "inventory.json").read_text(encoding="utf-8"))
    assert raw["documents"][e.doc_id]["lines"] == 3


# ---- encodings and line counts -------------------------------------------------------


@pytest.mark.parametrize("codec", ["utf-16-le", "utf-16-be"])
def test_a_utf16_csv_with_a_bom_is_a_table(tmp_path, codec):
    bom = b"\xff\xfe" if codec == "utf-16-le" else b"\xfe\xff"
    path = tmp_path / "export.csv"
    path.write_bytes(bom + TABLE.encode(codec))
    assert sniff(path) == ("tabular", "csv")
    info = classify_file(path, "tabular", "csv")
    assert (info.problem, info.lines) == (None, 3)
    assert decode(path.read_bytes())[0] == TABLE


def test_utf16_without_a_bom_is_binary(tmp_path):
    path = tmp_path / "export.csv"
    path.write_bytes(TABLE.encode("utf-16-le"))
    assert sniff(path) == ("other", "csv")


def test_a_utf8_bom_and_windows_1252_decode(tmp_path):
    assert decode(b"\xef\xbb\xbfa,b\n") == ("a,b\n", "utf-8")
    assert decode("Bilirrubina,0,5 µmol/L\n".encode("cp1252")) == ("Bilirrubina,0,5 µmol/L\n", "cp1252")


def test_bytes_no_allowed_encoding_fits_make_the_file_unreadable(tmp_path):
    path = tmp_path / "export.txt"
    path.write_bytes(b"value \x81 here\n")  # not UTF-8, and undefined in Windows-1252
    assert sniff(path) == ("text", "txt")
    info = classify_file(path, "text", "txt")
    assert (info.problem, info.lines) == ("unreadable", None)


@pytest.mark.parametrize(
    ("data", "lines"),
    [
        (b"a\nb\nc\n", 3),
        (b"a\nb\nc", 3),
        (b"a\r\nb\r\nc\r\n", 3),
        (b"a\rb\rc\r", 3),
        (b"a\rb\r\nc\nd", 4),
        (b"a\r\n\r\nb", 3),  # a blank line still counts
        (b"", 0),
        (b"\n", 1),
    ],
)
def test_crlf_and_lone_cr_line_counts(tmp_path, data, lines):
    path = tmp_path / "note.txt"
    path.write_bytes(data)
    assert classify_file(path, "text", "txt").lines == lines
    assert count_lines(data.decode()) == lines


def test_a_nul_past_the_first_kilobyte_still_makes_it_other(tmp_path):
    path = tmp_path / "export.csv"
    path.write_bytes(TABLE.encode() * 200 + b"\x00\x01\x02 binary tail")
    assert sniff(path) == ("tabular", "csv")  # the head looks like text
    info = classify_file(path, "tabular", "csv")
    assert (info.kind, info.lines, info.problem) == ("other", None, None)


@pytest.mark.parametrize("prefix", [b"", b"\xef\xbb\xbf"])
def test_a_crlf_across_a_read_block_counts_once(tmp_path, monkeypatch, prefix):
    import diagnoser.textfile as textfile

    monkeypatch.setattr(textfile, "_BLOCK", 4)
    data = prefix + b"ab\r\ncd\r\r\nef\rg\xc3\xa9h\n"  # é split across blocks too
    path = tmp_path / "note.txt"
    path.write_bytes(data)
    assert textfile.count_file_lines(path) == count_lines(data.decode("utf-8-sig")) == 5


def test_only_line_breaks_split_lines():
    assert count_lines("a\x0cb\x0bc d\x1ce\n") == 1  # str.splitlines would say 5


# ---- counts by format ----------------------------------------------------------------


def test_every_format_is_counted_with_no_file_name(tfx):
    rep = _scan(tfx)
    pa = totals(rep.inventory, rep.owners)["pa"]
    assert pa.by_format["csv"] == 2 and pa.by_format["tsv"] == 1
    assert pa.by_format["html"] == 1 and pa.by_format["htm"] == 1 and pa.by_format["docx"] == 2
    assert pa.by_format["pdf"] == 9 and pa.by_format["gdoc"] == 1
    # nine PDFs and the fixtures' Word file (5 lines), then five tables and notes, two web pages, a letter
    assert pa.documents == 9 + 1 + 5 + 2 + 1 and pa.lines == 5 + (3 + 3 + 3 + 3 + 2) + 2 + 2
    assert pa.other_files == 2  # the fixtures' gdoc link and the binary CSV
    text = "\n".join(summary_lines(rep))
    assert "by format: 2 csv, 2 docx, 1 gdoc, 1 htm, 1 html, 1 markdown, 1 md, 9 pdf, 1 tsv, 1 txt" in text
    assert "23 line(s) of text and tables" in text
    for name in (*FILES, "letter.docx", "exports"):
        assert name not in text


def test_the_command_prints_formats_and_no_names(tfx, run):
    code, out, err = run(tfx.ctx, "inventory")
    assert code == 0, err
    assert "by format:" in out and "2 csv" in out
    for name in (*FILES, "letter.docx"):
        assert name not in out + err
    for s in tfx.planted:
        assert s.lower() not in (out + err).lower()


def test_a_text_document_shows_lines_not_pages(tfx):
    rep = _scan(tfx)
    assert kinds_brief(_at(rep, "lab export.csv")) == "csv, 3 line(s)"
    assert kinds_brief(_at(rep, "plain note.txt")) == "txt, 2 line(s)"
    assert kinds_brief(_at(rep, "portal page.html")) == "html, 1 line(s)"
    unknown = _at(rep, "visit note.md")
    unknown.lines = None
    assert kinds_brief(unknown) == "md, lines unknown"


def test_the_page_shows_lines_and_formats(tfx):
    from diagnoser.serve.app import create_app
    from diagnoser.serve.page_base import ServeState

    _scan(tfx)
    origin = "http://127.0.0.1:54323"
    state = ServeState(ctx=tfx.ctx, port=54323, mode="real")
    c = TestClient(create_app(state), base_url=origin, follow_redirects=False)
    c.get("/_auth", params={"t": state.new_token()})
    page = c.get("/inventory").text
    assert "<th>Lines</th>" in page and "<th>By format</th>" in page
    assert "2 csv, 2 docx" in page and "csv, 3 line(s)" in page
    assert "csv, pages unknown" not in page and "txt, pages unknown" not in page


# ---- re-sniffing ---------------------------------------------------------------------


def test_only_other_entries_are_sniffed_again(tfx, monkeypatch):
    _scan(tfx)
    path = tfx.data_root / "private" / "inventory.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    # As a c1 inventory left them: tables and text were `other`.
    for v in raw["documents"].values():
        v["classifier"] = "c1"
        if v.get("kind") in ("tabular", "text"):
            v["kind"] = "other"
            v.pop("lines", None)
    path.write_text(json.dumps(raw), encoding="utf-8")

    read: list[str] = []
    real = inventory.classify_file

    def spy(p, kind, fmt):
        read.append(kind)
        return real(p, kind, fmt)

    monkeypatch.setattr(inventory, "classify_file", spy)
    rep = _scan(tfx)
    assert "pdf" not in read  # no PDF is opened again
    assert read.count("image") == 1  # the photo is: pictures are counted another way since c3
    assert read.count("tabular") == 2 and read.count("text") == 3 + 4  # the notes, two web pages, two Word files
    assert _at(rep, "lab export.csv").source_kind == "tabular"
    assert all(e.classifier == CLASSIFIER_VERSION for e in rep.inventory.entries.values() if not e.missing)
    digital = rep.inventory.lookup("pa1", "2025-03-14 Lab results.pdf")
    assert digital.page_kinds == ["digital"]
    read.clear()
    assert (_scan(tfx).classified, read) == (0, [])  # and a second run reads nothing


# ---- extract -------------------------------------------------------------------------


class _Refuse(Transcriber):
    model = "refuse"

    def transcribe(self, request):
        raise AssertionError("a table reached the transcriber")


def test_extract_skips_tables(tfx):
    """Text goes through route B since S3 (tests/test_extract_text.py); a table waits for route A."""
    rep = _scan(tfx)
    ids = [_at(rep, n).doc_id for n in ("lab export.csv", "lab export.tsv")]
    out = extract.run_extract(tfx.cfg, _Refuse(), ids)
    assert out.staged == 0
    assert out.skipped == {"no matching source mapping": 2}
    assert not any((tfx.data_root / "staging").rglob(f"{ids[0]}*"))
