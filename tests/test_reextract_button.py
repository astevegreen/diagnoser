"""W-40 (ING-6): the review page re-extracts a staged table or local text note under the current mapping."""

from fastapi.testclient import TestClient

from diagnoser import extract, gates, inventory, review_files, review_form, setup_reading, sources
from diagnoser.errors import GateRefused
from diagnoser.inventory import sha256_file
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from diagnoser.transcribe import FakeTranscriber

PORT = 54331
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
HEADER = "Test Name,Result,Units,Ref Range,Flag,Collected"
SPEC = {"layout": "labs", "test": "Test Name", "value": "Result", "collected_at": "Collected", "unit": "Units",
        "range": "Ref Range", "flag": "Flag", "date_format": "%Y-%m-%d", "vendor": "Synthetic Lab"}


def _client(fx):
    state = ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")
    return state, TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)


def _map(fx, spec):
    sources.propose(fx.data_root, "pa", "synlab", spec, "desktop")
    sources.confirm_proposal(fx.data_root, "pa", "synlab", "confirm", "desktop")


def _table(fx) -> str:
    p = fx.cfg.raw_roots["pa1"] / "labs" / "reextract.csv"
    p.parent.mkdir(parents=True, exist_ok=True)
    rows = [f"Synthetic test {i},{i + 1}.5,mg/dL,0-100,,2025-03-14" for i in range(3)]
    p.write_text(HEADER + "\n" + "\n".join(rows) + "\n", encoding="utf-8")
    return sha256_file(p)[:16]


def _note(fx) -> str:
    p = fx.cfg.raw_roots["pa1"] / "reextract_note.md"
    p.write_text("Synthetic visit note.\nNothing else.\n", encoding="utf-8")
    return sha256_file(p)[:16]


def _stage(fx, *doc_ids, text_as_note=False):
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    rep = extract.run_extract(fx.cfg, FakeTranscriber({}) if not text_as_note else None, list(doc_ids), text_as_note=text_as_note)
    assert rep.staged == len(doc_ids), rep.problems


def _units(fx, doc_id) -> list[str]:
    return [r.get("unit_raw") for r in review_files.load(fx.data_root, "pa", doc_id)["record"]["lab_results"]]


def test_button_shows_for_staged_table_and_text_note_only(fx):
    _map(fx, SPEC)
    table, note = _table(fx), _note(fx)
    _stage(fx, table)
    _stage(fx, note, text_as_note=True)
    _, client = _client(fx)
    for doc in (table, note):
        page = client.get(f"/review/pa/{doc}").text
        assert f'action="/review/pa/{doc}/reextract"' in page
        assert ("Re-read this note" if doc == note else "Re-extract with the current mapping") in page
        assert "uv run diagnoser" not in page  # the button is the way; no page names a command
    assert "Re-read this note" in client.get(f"/review/pa/{note}").text
    assert "Re-read this note" not in client.get(f"/review/pa/{table}").text
    assert "--text-as-note" not in client.get(f"/review/pa/{table}").text
    assert setup_reading.reextract_state(fx.data_root, "pa", note) == {"text_as_note": True, "stale": False, "missing": False}


def test_post_reextracts_a_table_after_a_mapping_change_and_the_rows_change(fx):
    _map(fx, SPEC)
    table = _table(fx)
    _stage(fx, table)
    assert _units(fx, table) == ["mg/dL"] * 3
    _, client = _client(fx)
    assert "older mapping" not in client.get(f"/review/pa/{table}").text

    _map(fx, SPEC | {"unit": "Ref Range"})
    page = client.get(f"/review/pa/{table}").text
    assert "Read under an older mapping" in page  # stale: the stored hash differs

    r = client.post(f"/review/pa/{table}/reextract", headers=POST)
    assert r.status_code == 303 and r.headers["location"] == f"/review/pa/{table}?msg=reextracted"
    assert _units(fx, table) == ["0-100"] * 3
    after = client.get(r.headers["location"]).text
    assert "Re-extracted under the current mapping" in after and "older mapping" not in after


def test_post_reextracts_a_text_note(fx):
    note = _note(fx)
    _stage(fx, note, text_as_note=True)
    _, client = _client(fx)
    r = client.post(f"/review/pa/{note}/reextract", headers=POST)
    assert r.status_code == 303 and "msg=reextracted" in r.headers["location"]


def test_post_refuses_a_document_that_would_need_a_paid_extract(fx, tmp_path):
    from diagnoser.pdflib import pymupdf

    p = fx.cfg.raw_roots["pa1"] / "scan.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Synthetic page")
    doc.save(p)
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    pdf = sha256_file(p)[:16]
    _stage_pdf = review_files.staging_path(fx.data_root, "pa", pdf)
    _stage_pdf.parent.mkdir(parents=True, exist_ok=True)
    _stage_pdf.write_text(
        '{"status": "staged", "record": {"source_kind": "digital", "extractor_version": "p1+m", "lab_results": []}}',
        encoding="utf-8",
    )
    assert setup_reading.reextract_state(fx.data_root, "pa", pdf) is None
    calls = []
    orig = extract.run_extract
    extract.run_extract = lambda *a, **k: calls.append(a) or orig(*a, **k)
    try:
        _, client = _client(fx)
        r = client.post(f"/review/pa/{pdf}/reextract", headers=POST)
    finally:
        extract.run_extract = orig
    assert r.status_code == 422 and "paid extract" in r.text and not calls


def test_post_honours_the_run_lock(fx):
    _map(fx, SPEC)
    table = _table(fx)
    _stage(fx, table)
    state, client = _client(fx)
    before = review_files.load(fx.data_root, "pa", table)
    _map(fx, SPEC | {"unit": "Ref Range"})
    assert state.run_lock.acquire(blocking=False)
    try:
        r = client.post(f"/review/pa/{table}/reextract", headers=POST)
    finally:
        state.run_lock.release()
    assert r.status_code == 409 and "already running" in r.text
    assert review_files.load(fx.data_root, "pa", table)["record"] == before["record"]


def test_post_honours_the_encryption_gate(fx, monkeypatch):
    _map(fx, SPEC)
    table = _table(fx)
    _stage(fx, table)
    _, client = _client(fx)
    _map(fx, SPEC | {"unit": "Ref Range"})

    def refuse(ctx, cfg, *, what):
        raise GateRefused(f"{what} refused: BitLocker reports off.")

    monkeypatch.setattr(gates, "check_encryption", refuse)
    r = client.post(f"/review/pa/{table}/reextract", headers=POST)
    assert r.status_code == 403 and "BitLocker" in r.text
    assert _units(fx, table) == ["mg/dL"] * 3


def test_a_saved_draft_is_announced_as_set_aside(fx):
    _map(fx, SPEC)
    table = _table(fx)
    _stage(fx, table)
    _, client = _client(fx)
    assert "saved draft aside" not in client.get(f"/review/pa/{table}").text
    review_form.save_draft(fx.data_root, "pa", table, {"doc_type": "lab_export"})
    assert "Re-extracting sets your saved draft aside." in client.get(f"/review/pa/{table}").text


def test_a_skipped_re_extract_reads_once_not_doubled(fx):
    _map(fx, SPEC)
    table = _table(fx)
    _stage(fx, table)
    (fx.cfg.raw_roots["pa1"] / "labs" / "reextract.csv").write_text(HEADER + "\nX,1,u,0-1,,2025-03-14\n", encoding="utf-8")
    _, client = _client(fx)
    r = client.post(f"/review/pa/{table}/reextract", headers=POST)
    assert r.status_code == 422
    assert "Not re-extracted: file changed since the inventory" in r.text
    assert r.text.lower().count("not re-extracted") == 1


def test_a_missing_mapping_is_marked(fx):
    _map(fx, SPEC)
    table = _table(fx)
    _stage(fx, table)
    _, client = _client(fx)
    assert "no longer exists" not in client.get(f"/review/pa/{table}").text
    for f in (fx.data_root / "mappings" / "sources" / "pa").glob("*.toml"):
        f.unlink()
    assert setup_reading.reextract_state(fx.data_root, "pa", table)["missing"] is True
    assert "no longer exists" in client.get(f"/review/pa/{table}").text
