"""What PyMuPDF prints can quote a file's text, so the package turns it off (PLAN §4.5 output rule)."""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "diagnoser"
WORD = "zquillonword"
BARE = "import sys, pymupdf; pymupdf.open(sys.argv[1])[0].get_pixmap()"
READ = """
import sys
from pathlib import Path
from diagnoser.extract import read_pages
read_pages(Path(sys.argv[1]), ["digital"], None)
"""
INVENTORY = """
import shutil, sys
from pathlib import Path
from diagnoser import gates
from diagnoser.cli import main
from diagnoser.fixtures import build_fixtures
gates.reader = lambda drives: {d: 2 for d in drives}
path = Path(sys.argv[1])
fx = build_fixtures(path.parent / "fx")
shutil.copy(path, next(iter(fx.cfg.raw_roots.values())) / path.name)
sys.exit(main(["inventory"], ctx=fx.ctx))
"""
ITS_OWN = "from diagnoser.pdflib import pymupdf; pymupdf.message({0!r}); pymupdf.log({0!r})".format(WORD)
# PyMuPDF prints what MuPDF stored during a conversion even with MuPDF's two flags off.
CONVERT = """
import sys
{imports}
pymupdf.TOOLS.mupdf_display_errors(False)
pymupdf.TOOLS.mupdf_display_warnings(False)
pymupdf.open(sys.argv[1]).convert_to_pdf()
"""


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
    proc = subprocess.run([sys.executable, "-c", code, str(path)], capture_output=True, text=True, encoding="utf-8", check=True, timeout=300)
    return proc.stdout + proc.stderr


@pytest.mark.slow
def test_a_damaged_pdfs_text_never_reaches_the_console(damaged):
    assert WORD in _run(BARE, damaged)  # the file does make MuPDF quote it
    assert _run(READ, damaged) == ""


@pytest.mark.slow
def test_inventory_prints_nothing_from_a_damaged_pdf(damaged):
    out = _run(INVENTORY, damaged)
    assert out and WORD not in out and "MuPDF" not in out


@pytest.mark.slow
def test_pymupdfs_own_messages_are_off(damaged):
    assert _run(ITS_OWN, damaged) == ""
    assert WORD in _run(CONVERT.format(imports="import pymupdf"), damaged)
    assert _run(CONVERT.format(imports="from diagnoser.pdflib import pymupdf"), damaged) == ""


def test_only_pdflib_imports_pymupdf():
    for path in SRC.rglob("*.py"):
        if path.name == "pdflib.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            assert not {n.split(".")[0] for n in names} & {"pymupdf", "fitz"}, f"{path.name} imports PyMuPDF past pdflib"
