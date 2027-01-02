"""`extract` counts its pages before it sends them: the dry run, the page ceiling, test batches and scan images.

The ceiling is machine.toml's `[extract] page_ceiling` (default 50, owner, 12 Dec 2026): a run over it asks first,
on the CLI with `--yes` and on the page with an explicit tick, and a document longer than it is refused.
"""

import contextlib
import random

import pytest
from conftest import confirm_settings
from test_extract import RECORDINGS, _doc_id, _fake, _unverify, efx, no_network  # noqa: F401  (fixtures)
from test_scan import FakeEngine
from test_setup_actions import POST, _make_client, fake_keyring  # noqa: F401  (fixture)

from diagnoser import cli, extract, inventory, keystore, setup_papers, setup_reading
from diagnoser.config import EXTRACT_PAGE_CEILING, ConfigError, MachineConfig
from diagnoser.serve.page_base import ServeState


def _set_pages(fx, pages: dict[str, int], blank: int = 0) -> None:
    """Give inventory entries, by doc_id, that many digital pages, and `blank` blank ones after them."""
    inv = inventory.Inventory.load_or_empty(fx.data_root / "private" / "inventory.json")
    for doc_id, n in pages.items():
        inv.entries[doc_id].page_kinds = ["digital"] * n + ["blank"] * blank
        inv.entries[doc_id].pages = n + blank
    inventory.write(fx.cfg, inv)


def _set_ceiling(fx, n: int):
    fx.cfg.extract_page_ceiling = n
    fx.ctx.machine_toml.write_text(fx.cfg.to_toml(), encoding="utf-8")
    return fx.ctx.load()


def _staged_files(fx) -> list:
    return [p for p in (fx.data_root / "staging").glob("*/*.json")]


# ---- machine.toml ---------------------------------------------------------------------


def test_the_page_ceiling_defaults_to_50_and_is_read_from_machine_toml():
    assert EXTRACT_PAGE_CEILING == 50 and MachineConfig.from_toml("").extract_page_ceiling == 50
    cfg = MachineConfig.from_toml("[extract]\npage_ceiling = 20\n")
    assert cfg.extract_page_ceiling == 20
    assert MachineConfig.from_toml(cfg.to_toml()).extract_page_ceiling == 20  # the page's saves keep it
    for bad in ('[extract]\npage_ceiling = "many"\n', "[extract]\npage_ceiling = 0\n", "[extract]\npage_ceiling = true\n"):
        with pytest.raises(ConfigError, match="page_ceiling"):
            MachineConfig.from_toml(bad)


# ---- the dry run ----------------------------------------------------------------------


def test_a_dry_run_counts_exactly_what_a_run_sends(efx):
    _unverify(efx)
    dr = extract.dry_run(efx.cfg, "fake", None)
    assert _staged_files(efx) == []  # it writes nothing
    fake = _fake(efx)  # it has replies for the digital fixtures only: a scan's request is still sent, and counted
    rep = extract.run_extract(efx.cfg, fake, None, engine=FakeEngine())
    first = {}
    for call in fake.calls:
        first.setdefault(call.sha256, len(call.pages) or 1)  # a text document counts as one; a poor page's second reading isn't in the estimate
    assert dr.documents == len(first) > 0
    assert dr.pages == sum(first.values()) > dr.documents  # the packet's blank page isn't counted, its other two are
    assert dr.skipped and all(rep.skipped[reason] == n for reason, n in dr.skipped.items())  # under the run's own reasons


def test_a_text_document_sent_to_gemini_counts_as_one_page(efx):
    pa1 = efx.cfg.raw_roots["pa1"]
    (pa1 / "visit_notes.md").write_text("# Visit summary\nSynthetic note.\n", encoding="utf-8")
    inventory.write(efx.cfg, inventory.scan(efx.cfg).inventory)
    as_note = extract.dry_run(efx.cfg, "fake", None, text_as_note=True)
    sent = extract.dry_run(efx.cfg, "fake", None)
    assert (sent.documents, sent.pages, sent.local) == (as_note.documents + 2, as_note.pages + 2, as_note.local - 2)  # and the fixtures' Word file


def test_the_estimate_is_worded_as_one_and_uses_the_named_rate():
    assert extract.PAGE_COST_USD == (0.01, 0.02)
    assert extract.estimate(60) == "about $0.60 to $1.20"
    lines = extract.dry_run_lines(extract.DryRun(documents=3, pages=60, ceiling=50))
    assert lines[0].startswith("Nothing sent. 3 document(s) would go to Gemini, 60 page(s) in all: about $0.60 to $1.20")
    assert "an estimate" in lines[0] and "$0.01 to $0.02 a page" in lines[0]
    assert "ceiling of 50 pages" in lines[-1] and "--yes" in lines[-1]
    assert not any("ceiling" in ln for ln in extract.dry_run_lines(extract.DryRun(pages=50, ceiling=50)))


def test_cli_dry_run_prints_pages_and_the_estimate_and_sends_nothing(efx, run, monkeypatch):
    confirm_settings(efx)

    def no_transcriber():
        raise AssertionError("a dry run made a transcriber")

    monkeypatch.setattr(cli, "make_transcriber", no_transcriber)
    code, out, err = run(efx.ctx, "extract", "--all", "--dry-run")
    assert code == 0, err
    assert out.startswith("Nothing sent. ") and "page(s) in all: about $" in out and "an estimate" in out
    assert _staged_files(efx) == []
    low = (out + err).lower()
    for planted in efx.planted:
        assert planted.lower() not in low


# ---- the ceiling ----------------------------------------------------------------------


def test_cli_asks_before_a_run_over_the_ceiling_and_yes_goes_ahead(efx, run, monkeypatch):
    confirm_settings(efx)
    _unverify(efx)
    _set_ceiling(efx, 1)
    fake = _fake(efx)
    monkeypatch.setattr(cli, "make_transcriber", lambda: fake)
    docs = [_doc_id(efx, "digital"), _doc_id(efx, "letterhead")]  # one page each: two pages, over a ceiling of one

    code, out, err = run(efx.ctx, "extract", *docs)
    assert code == 2 and fake.calls == [] and _staged_files(efx) == []
    assert "2 page(s) in all: about $0.02 to $0.04" in out and "--yes" in err

    code, out, err = run(efx.ctx, "extract", *docs, "--yes")
    assert code == 0, err
    assert "Sending 2 page(s) to Gemini: about $0.02 to $0.04 (an estimate)." in out and "Staged 2 document(s)" in out


def test_a_run_under_the_ceiling_needs_no_yes(efx, run, monkeypatch):
    confirm_settings(efx)
    _unverify(efx)
    monkeypatch.setattr(cli, "make_transcriber", lambda: _fake(efx))
    code, out, err = run(efx.ctx, "extract", _doc_id(efx, "digital"))
    assert code == 0, err
    assert "Staged 1 document(s)" in out and "Sending 1 page(s)" in out


def test_a_document_over_the_ceiling_is_refused_split_it(efx):
    _unverify(efx)
    doc = _doc_id(efx, "letterhead")
    _set_pages(efx, {doc: EXTRACT_PAGE_CEILING + 1})
    reason = extract.split_reason(EXTRACT_PAGE_CEILING)
    assert "split it" in reason
    fake = _fake(efx)
    rep = extract.run_extract(efx.cfg, fake, [doc])  # named, too
    assert rep.staged == 0 and rep.skipped == {reason: 1} and fake.calls == []
    assert extract.dry_run(efx.cfg, "fake", [doc]).skipped == {reason: 1}
    ids, preview = setup_papers.select_extract_candidates(efx.cfg, file_type="pdf")
    assert doc not in ids and preview.skipped[reason] == 1
    _set_pages(efx, {doc: EXTRACT_PAGE_CEILING})  # at the ceiling it goes
    assert extract.dry_run(efx.cfg, "fake", [doc]).pages == EXTRACT_PAGE_CEILING


def test_a_document_counts_its_blank_pages_against_the_ceiling_but_a_run_counts_only_those_it_sends(efx):
    _unverify(efx)
    doc = _doc_id(efx, "letterhead")
    _set_pages(efx, {doc: EXTRACT_PAGE_CEILING - 1}, blank=2)  # 51 pages in the file, 49 of them sent
    dr = extract.dry_run(efx.cfg, "fake", [doc])
    assert dr.skipped == {extract.split_reason(EXTRACT_PAGE_CEILING): 1} and dr.pages == 0
    _set_pages(efx, {doc: 3}, blank=2)  # 5 pages in the file: the run's count is the 3 it sends
    assert extract.dry_run(efx.cfg, "fake", [doc]).pages == 3


def test_the_page_refuses_a_batch_over_the_ceiling_until_it_is_confirmed_at_its_own_count(efx):
    _unverify(efx)
    cfg = _set_ceiling(efx, 1)
    state = ServeState(ctx=efx.ctx, port=54331, mode="real")
    fake = _fake(efx)
    with pytest.raises(setup_reading.PagesOverCeiling) as exc:
        setup_reading.run_extract_action(state, cfg, fake, file_type="pdf", batch_limit=2)
    msg = str(exc.value)
    assert msg.startswith("This batch would send 2 pages to Gemini, about $0.02 to $0.04 (an estimate)")
    assert "limit of 1 pages" in msg
    assert exc.value.href == "/setup/run/extract?file_type=pdf&batch_limit=2&text_as_note=#extract-confirm"
    with pytest.raises(setup_reading.PagesOverCeiling, match="The go-ahead was for 40 pages, but this batch would send 2"):
        setup_reading.run_extract_action(state, cfg, fake, file_type="pdf", batch_limit=2, confirm_pages=40)
    assert fake.calls == [] and _staged_files(efx) == []
    with contextlib.suppress(setup_reading.NotAllRead):  # which two PDFs come first changes with the session, and the fake has no reply for some
        setup_reading.run_extract_action(state, cfg, fake, file_type="pdf", batch_limit=2, confirm_pages=2)
    assert fake.calls


def test_the_preview_and_the_page_count_skip_refused_replies_under_the_same_model(efx):
    from test_extract import LABS, _reply

    _unverify(efx)
    nfd = _doc_id(efx, "nfd")
    refused = _fake(efx, {**RECORDINGS, "nfd": _reply(LABS, doc_type=7)}, model="other-model")
    extract.run_extract(efx.cfg, refused, [nfd])  # its reply is kept, refused, under "other-model" only
    for model in ("other-model", "fake"):
        ids, preview = setup_papers.select_extract_candidates(efx.cfg, file_type="pdf", model=model)
        plan = setup_reading.extract_plan(efx.cfg, ids, text_as_note=False, model=model)
        assert (nfd in ids) == (model == "fake")
        assert plan.pages == preview.pages  # one model: the box's count is the preview's


def _inventoried(fx):
    """The fixtures inventoried, without efx's socket guard: the page's test client needs a socket pair. A key is in the fake vault,
    since without one the page offers no read button (test_key_first.py)."""
    keystore.store_gemini_key("AIzaSYNTHETICkey0123456789abcdef")
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    _unverify(fx)
    return fx


def test_the_confirm_screen_shows_pages_the_estimate_and_the_go_ahead_box(fx, fake_keyring):
    kept_here = "/setup/run/extract?text_as_note=1"
    efx = _inventoried(fx)
    _, client = _make_client(efx)
    page = client.get(kept_here).text
    preview = setup_papers.preview_extract(efx.cfg)
    kept = setup_reading.extract_plan(efx.ctx.load(), None, text_as_note=True, model="gemini-any")  # the box is ticked, so text stays here
    assert 0 < kept.pages < preview.pages and "This batch:" not in page
    counted = page[page.index('id="extract-estimate"'):].split("</p>")[0]  # one count: what the form sends as it stands
    assert f"{kept.pages} page(s) go to Gemini, {kept.estimate}" in " ".join(counted.split()) and str(preview.estimate) not in counted
    assert f"Then {preview.pages} page(s) go to Gemini in all" in page  # beside the box that would change it
    assert preview.estimate in page and "This is an estimate" in page
    assert 'name="confirm_pages"' not in page  # under the ceiling: no box
    cfg = _set_ceiling(efx, 1)
    page = client.get(kept_here).text
    plan = setup_reading.extract_plan(cfg, None, text_as_note=True, model="gemini-any")  # the box is ticked, so text stays here
    assert f'name="confirm_pages" value="{plan.pages}"' in page  # the tick carries the count it was given for
    assert f"Send {plan.pages} pages to Gemini in this run, {plan.estimate}" in page
    # the refusal's link: the same box for the batch the owner picked, with that batch's own count
    ids, _ = setup_papers.select_extract_candidates(cfg, file_type="pdf", batch_limit=3)
    batch = setup_reading.extract_plan(cfg, ids, text_as_note=False, model="gemini-any")
    assert 1 < batch.pages < plan.pages
    page = client.get("/setup/run/extract?file_type=pdf&batch_limit=3&text_as_note=").text
    assert f'name="confirm_pages" value="{batch.pages}"' in page and f"Send {batch.pages} pages to Gemini in this run, {batch.estimate}" in page
    assert '<option value="pdf" selected>' in page and '<option value="3" selected>' in page
    assert '<option value="all" selected>' not in page and '<option value="" selected>' not in page


def test_a_batch_under_the_limit_shows_its_own_pages_too(fx, fake_keyring):
    efx = _inventoried(fx)
    cfg = _set_ceiling(efx, 500)
    _, client = _make_client(efx)
    ids, _ = setup_papers.select_extract_candidates(cfg, file_type="pdf", batch_limit=3)
    batch, everything = (setup_reading.extract_plan(cfg, d, text_as_note=False, model="gemini-any") for d in (ids, None))
    assert 0 < batch.pages < everything.pages
    page = client.get(setup_reading.extract_batch_href("pdf", 3, False)).text
    assert f'id="extract-confirm"><strong>This batch:</strong> {batch.pages} page(s) to Gemini, {batch.estimate}' in page
    assert 'name="confirm_pages"' not in page
    page = client.get(setup_reading.extract_batch_href("csv", None, False)).text
    assert "<strong>This batch:</strong> nothing goes to Gemini." in page


def test_the_task_route_refuses_before_it_starts(fx, fake_keyring, monkeypatch):
    efx = _inventoried(fx)
    _set_ceiling(efx, 1)
    fake = _fake(efx)
    monkeypatch.setattr(cli, "make_transcriber", lambda: fake)
    _, client = _make_client(efx)
    r = client.post("/setup/tasks/extract", headers={**POST, "Accept": "application/json"},
                    data={"file_type": "pdf", "batch_limit": "3"})
    assert r.status_code == 422 and "pages to Gemini" in r.json()["error"] and fake.calls == []
    href = "/setup/run/extract?file_type=pdf&batch_limit=3&text_as_note=#extract-confirm"
    assert r.json()["fixes"][0] == {"label": "Check this batch's pages", "href": href, "method": "get"}
    # without the page's script: the same refusal on the Setup page, with the same link
    r = client.post("/setup/run/extract", headers=POST, data={"file_type": "pdf", "batch_limit": "3", "confirm_pages": "99"})
    assert r.status_code == 422 and "The go-ahead was for 99 pages" in r.text and "batch_limit=3" in r.text
    assert fake.calls == []


# ---- test batches go smallest first ----------------------------------------------------


def test_a_test_batch_takes_the_shortest_files_first(efx):
    _unverify(efx)
    target = _doc_id(efx, "spouse")
    others = [d for d in extract.Batch(efx.cfg, None, None, file_types={"pdf"}).wanted if d != target]
    assert others
    _set_pages(efx, {**{d: 5 for d in others}, target: 1})
    ids, preview = setup_papers.select_extract_candidates(efx.cfg, file_type="pdf", batch_limit=1)
    assert ids == [target] and preview.pages == 1
    assert extract.Batch(efx.cfg, "fake", None, file_types={"pdf"}, limit=1).wanted == [target]
    fake = _fake(efx)
    rep = extract.run_extract(efx.cfg, fake, None, file_types={"pdf"}, limit=1)
    assert rep.staged == 1 and {c.sha256[:16] for c in fake.calls} == {target}


# ---- scan images -----------------------------------------------------------------------


def test_a_scan_page_goes_as_a_jpeg_far_smaller_than_the_png(efx):
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    rnd = random.Random(7)
    for i in range(40):  # a synthetic lab sheet
        page.insert_text((50, 60 + 17 * i), f"Synthetic test {i:02d}   {rnd.random() * 100:6.2f} mg/dL   ref 10-{50 + i}", fontsize=10)
    # speckle, as a scanner leaves it, drawn as a full-page image over the text
    pix = page.get_pixmap(dpi=extract.SCAN_DPI)
    noisy = bytes(max(0, min(255, b - 12 + rnd.randint(-10, 10))) for b in pix.samples)
    img = pymupdf.Pixmap(pymupdf.csRGB, pix.width, pix.height, noisy, 0)
    scan = pymupdf.open()
    scan.new_page(width=612, height=792).insert_image(pymupdf.Rect(0, 0, 612, 792), pixmap=img)
    sent = extract.scan_image(scan[0])
    png = scan[0].get_pixmap(dpi=extract.SCAN_DPI).tobytes("png")
    assert sent[:3] == b"\xff\xd8\xff"  # JPEG
    assert len(sent) * 4 < len(png), (len(sent), len(png))
    back = pymupdf.Pixmap(sent)
    assert abs(back.width - 612 * extract.SCAN_DPI / 72) <= 1  # still 200 dpi


def test_a_scan_is_sent_as_jpeg_and_a_digital_page_as_png(efx):
    _unverify(efx)
    fake = _fake(efx)  # it has no reply for the scan: the request is what counts
    extract.run_extract(efx.cfg, fake, [_doc_id(efx, "scan_text_layer"), _doc_id(efx, "digital")], engine=FakeEngine())
    by_doc = {c.sha256[:16]: c.pages[0] for c in fake.calls}
    scan_page, digital_page = by_doc[_doc_id(efx, "scan_text_layer")], by_doc[_doc_id(efx, "digital")]
    assert scan_page.mime == "image/jpeg" and scan_page.image[:3] == b"\xff\xd8\xff"
    assert digital_page.mime == "image/png" and digital_page.image[:8] == b"\x89PNG\r\n\x1a\n"


def test_a_batch_size_the_select_cannot_show_reopens_as_all_files_for_the_box_too(fx, fake_keyring):
    efx = _inventoried(fx)
    cfg = _set_ceiling(efx, 1)
    _, client = _make_client(efx)
    page = client.get("/setup/run/extract?file_type=pdf&batch_limit=2&text_as_note=").text
    ids, _ = setup_papers.select_extract_candidates(cfg, file_type="pdf")
    every_pdf = setup_reading.extract_plan(cfg, ids, text_as_note=False, model="gemini-any")
    assert '<option value="" selected>' in page and '<option value="pdf" selected>' in page
    assert f'name="confirm_pages" value="{every_pdf.pages}"' in page  # the box counts what the select shows
    assert every_pdf.pages > 3
