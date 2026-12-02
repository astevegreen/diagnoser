"""MuPDF's own messages can quote a file's text, so nothing in the package lets them out (PLAN §4.5 output rule)."""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "diagnoser"
WORD = "zquillonword"
READ = """
import sys
from pathlib import Path
from diagnoser.pages import classify_file
from diagnoser.extract import read_pages
path = Path(sys.argv[1])
info = classify_file(path, "pdf", "pdf")
read_pages(path, ["digital"], None)
print(info.pages)
"""
BARE = "import sys, pymupdf; pymupdf.open(sys.argv[1])[0].get_pixmap()"


@pytest.fixture
def damaged(tmp_path):
    """A PDF whose content stream holds a stray word, as a damaged or odd file's does."""
    import pymupdf

    path = tmp_path / "damaged.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), "Synthetic page text for the test")
        xref = page.get_contents()[0]
        doc.update_stream(xref, doc.xref_stream(xref) + f"\n{WORD} 1 2 {WORD}\n".encode())
        doc.save(path)
    return path


def _run(code, path):
    proc = subprocess.run([sys.executable, "-c", code, str(path)], capture_output=True, text=True, check=True, timeout=120)
    return proc.stdout + proc.stderr


def test_a_damaged_pdfs_text_never_reaches_the_console(damaged):
    assert WORD in _run(BARE, damaged)  # the file does make MuPDF quote it
    assert _run(READ, damaged).strip() == "1"


def test_only_pdflib_imports_pymupdf():
    for path in SRC.rglob("*.py"):
        if path.name == "pdflib.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            assert not {n.split(".")[0] for n in names} & {"pymupdf", "fitz"}, f"{path.name} imports PyMuPDF past pdflib"
