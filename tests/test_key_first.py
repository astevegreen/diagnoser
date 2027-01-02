"""Without a reader key, Setup says what the key is for, and New papers offers to read only what can be read. Synthetic files only."""

from html import unescape

import pytest
from fastapi.testclient import TestClient

from diagnoser import inventory, setup_checklist, sources
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8802
ORIGIN = f"http://127.0.0.1:{PORT}"
READ = "Yes, read these papers"
SAID = "Your AI reader key is not saved yet"


@pytest.fixture
def state(fx):
    for folder in ("verified", "staging"):
        for path in (fx.data_root / folder).glob("*/*.json"):
            path.unlink()
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    return ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")


def _page(state, path):
    return unescape(TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False).get(path).text)


def test_new_papers_says_it_first_and_offers_no_read_button(state):
    page = _page(state, "/setup/run/extract")
    assert page.count(SAID) == 1 and page.index(SAID) < page.index('id="authors"')  # before the questions and the list of files
    assert page.index(SAID) < page.index('id="extract-preview-heading"')
    box = page[page.index('id="key-first"'):].split("</div>")[0]
    assert box.count("<a ") == 1 and 'href="/setup#gemini-key"' in box
    assert READ not in page and "ready to read" not in page


def test_what_needs_no_key_can_still_be_read(state):
    page = _page(state, "/setup/run/extract")
    assert 'href="/setup/run/extract?file_type=text&text_as_note=1"' in page
    notes = _page(state, "/setup/run/extract?file_type=text&text_as_note=1")
    assert READ in notes and SAID in notes and '<option value="pdf"' not in notes and '<option value="all"' not in notes
    assert READ not in _page(state, "/setup/run/extract?file_type=text&text_as_note=0")  # sent to the reader, so it needs the key
    assert READ not in _page(state, "/setup/run/extract?file_type=pdf")


def test_a_batch_that_needs_no_key_names_its_kind(state):
    """The shortest files first: a batch of all kinds may hold only spreadsheets, and "All" isn't offered while a PDF waits."""
    folder = state.ctx.load().raw_roots["pa1"]
    for p in folder.glob("*.md"):
        p.unlink()
    for n in range(3):
        (folder / f"panel{n}.csv").write_text(f"Test,Value,Unit,Date\nTSH,2.{n},mIU/L,2026-01-10\n", encoding="utf-8")
    mapping = sources.mapping_path(state.ctx.load().data_root, "pa", "synth-labs")
    mapping.parent.mkdir(parents=True, exist_ok=True)
    mapping.write_text('source = "synth-labs"\n\n[tables.main]\nlayout = "labs"\ntest = "Test"\nvalue = "Value"\nunit = "Unit"\n'
                       'collected_at = "Date"\ndate_format = "%Y-%m-%d"\n', encoding="utf-8")
    inventory.write(state.ctx.load(), inventory.scan(state.ctx.load()).inventory)
    page = _page(state, "/setup/run/extract?batch_limit=3")
    assert READ in page and SAID in page and page.count("panel") >= 3
    assert '<option value="csv" selected>' in page and '<option value="text" selected>' not in page
    assert 'name="shown_batch" value="csv:3"' in page and "Files in this batch:" in page


def test_with_a_key_the_page_is_as_it_was(state):
    state.demo_gemini_key_set = True
    page = _page(state, "/setup/run/extract")
    assert READ in page and SAID not in page and "ready to read" in page and '<option value="pdf"' in page


def test_setup_says_what_the_key_is_for(state):
    page = _page(state, "/setup")
    assert "Needed to read PDFs and photos. Not needed for spreadsheets and notes" in page and "local CSVs" not in page
    assert setup_checklist.KEY_NEEDED in page
    assert "Needed to read PDFs and photos." in page[page.index('id="gemini-key"'):].split("</section>")[0]
