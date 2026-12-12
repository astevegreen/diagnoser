"""The synthetic fixtures are the same bytes in every process, so a doc_id (the sha256 of a raw file) is too.

MuPDF draws each PDF's trailer ID at random and `zipfile` stamps entries with the clock, so the same fixture built in
two pytest workers had two doc_ids and a test that sorted by doc_id was flaky. `fixtures.py` now pins both.
The one exception is the password-protected PDF: its key, salts and IVs are random in MuPDF, so it keeps its bytes
only within one process (which is all a test needs); it is counted, not compared.
"""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

from diagnoser.fixtures import build_fixtures


def describe(fx) -> dict:
    """Every raw file's sha256 by its path under the fixture's base, and how many password-protected ones were left out."""
    roots = [*fx.cfg.raw_roots.values(), fx.base / "downloads", fx.cfg.genome_reports.parent.parent]
    files, locked = {}, 0
    for root in roots:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                data = path.read_bytes()
                if b"/Encrypt" in data:
                    locked += 1
                else:
                    files[path.relative_to(fx.base).as_posix()] = hashlib.sha256(data).hexdigest()
    return {"locked": locked, "files": files}


if __name__ == "__main__":  # a fresh process: build the fixtures in the folder given, and print what they hold (ASCII, as JSON)
    print(json.dumps(describe(build_fixtures(Path(sys.argv[1])))))


def test_fixtures_built_in_another_process_are_byte_identical(fx, tmp_path):
    here = describe(fx)
    assert len(here["files"]) > 15 and here["locked"] == 1  # the check covers the PDFs, zips and scans
    assert any(name.endswith(".zip") for name in here["files"]) and any(name.endswith(".pdf") for name in here["files"])
    done = subprocess.run([sys.executable, "-I", __file__, str(tmp_path / "other")], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout.strip().splitlines()[-1]) == here
