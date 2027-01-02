"""Local-only Markdown and plain-text note import (`--text-as-note` and `/setup/run/extract`)."""

from __future__ import annotations

import json
import sqlite3
import types

from conftest import pressed
from fastapi.testclient import TestClient

from diagnoser import cli, extract, fixtures, inventory, keystore, rebuild, review_save
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 54325
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}


def _make_client(fx, mode: str = "real"):
    state = ServeState(ctx=fx.ctx, port=PORT, mode=mode)
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    if mode == "real":
        r = client.get("/_auth", params={"t": state.new_token()})
        assert r.status_code == 302
    return state, client


def _fake_keyring(monkeypatch, initial: dict | None = None):
    store: dict[tuple[str, str], str] = dict(initial or {})

    class FakeBackend:
        pass

    kr = types.SimpleNamespace(
        get_password=lambda s, a: store.get((s, a)),
        set_password=lambda s, a, v: store.__setitem__((s, a), v),
        get_keyring=lambda: FakeBackend(),
    )
    monkeypatch.setattr(keystore, "_keyring", lambda: kr)
    return store


def test_text_as_note_stages_scrubbed_note_without_gemini_and_rebuilds(fx):
    cfg = fx.ctx.load()
    pa1 = cfg.raw_roots["pa1"]
    md = pa1 / "visit_notes.md"
    md.write_text(
        f"# Visit summary\nPatient: {fixtures.OWNER}\nEmail: {fixtures.EMAIL}\nZindle stiffness improved.\n",
        encoding="utf-8",
    )
    rep_inv = inventory.scan(cfg)
    inventory.write(cfg, rep_inv.inventory)
    doc_id = next(d for d, e in rep_inv.inventory.entries.items() if e.path == "visit_notes.md")

    rep = extract.run_extract(cfg, None, [doc_id], text_as_note=True)
    assert rep.staged == 1
    assert rep.text_staged == 1
    assert rep.lab_rows == 0
    assert not rep.skipped

    staging_path = fx.data_root / "staging" / "pa" / f"{doc_id}.json"
    staged = json.loads(staging_path.read_text(encoding="utf-8"))
    rec = staged["record"]
    assert rec["source_kind"] == "text"
    assert rec["doc_type"] == "other"
    assert rec["lines"] == 4
    assert rec["extractor_version"] == "text-note-text-1"
    (note,) = rec["notes"]
    assert note["line"] == 1
    assert note["line_end"] == 4
    assert note["section"] == "full_text"
    assert "Zindle stiffness improved." in note["text"]
    assert fixtures.OWNER not in note["text"]
    assert fixtures.EMAIL not in note["text"]
    assert "[redacted]" in note["text"]

    # Verify on the review path and rebuild into SQLite
    review_save.verify(
        fx.data_root, "pa", doc_id,
        {"doc_type": "personal_note", "doc_date": "2026-02-01", "authored_by": "self"},
        machine="desktop",
    )
    conn = sqlite3.connect(":memory:")
    rebuild.build(conn, fx.data_root)
    rows = conn.execute("SELECT line, line_end, section, text FROM notes WHERE doc_id = ?", (doc_id,)).fetchall()
    assert len(rows) == 1
    assert rows[0][:3] == (1, 4, "full_text")
    assert "Zindle stiffness improved." in rows[0][3]
    assert fixtures.OWNER not in rows[0][3]


def test_single_line_text_as_note_omits_line_end(fx):
    cfg = fx.ctx.load()
    pa1 = cfg.raw_roots["pa1"]
    (pa1 / "short.md").write_text("Single line note with no PII.\n", encoding="utf-8")
    rep_inv = inventory.scan(cfg)
    inventory.write(cfg, rep_inv.inventory)
    doc_id = next(d for d, e in rep_inv.inventory.entries.items() if e.path == "short.md")

    rep = extract.run_extract(cfg, None, [doc_id], text_as_note=True)
    assert rep.staged == 1
    staged = json.loads((fx.data_root / "staging" / "pa" / f"{doc_id}.json").read_text(encoding="utf-8"))
    (note,) = staged["record"]["notes"]
    assert note["line"] == 1
    assert "line_end" not in note


def test_cli_extract_text_as_note_stages_without_calling_transcriber(fx, run, monkeypatch):
    cfg = fx.ctx.load()
    pa1 = cfg.raw_roots["pa1"]
    (pa1 / "local_only.md").write_text(f"Note for {fixtures.OWNER}: sleep better.\n", encoding="utf-8")
    rep_inv = inventory.scan(cfg)
    inventory.write(cfg, rep_inv.inventory)
    doc_id = next(d for d, e in rep_inv.inventory.entries.items() if e.path == "local_only.md")

    class BoomTranscriber:
        model = "boom"

        def transcribe(self, request):
            raise AssertionError("transcriber must not be called with --text-as-note")

    monkeypatch.setattr(cli, "make_transcriber", lambda: BoomTranscriber())
    code, out, err = run(fx.ctx, "extract", doc_id, "--text-as-note")
    assert code == 0, err
    assert "Staged 1 document(s)" in out
    assert "1 text, Word or web page" in out
    assert fixtures.OWNER not in out + err
    assert "local_only.md" not in out + err


def test_setup_extract_page_checkbox_and_local_note_run_without_api_key(fx, monkeypatch):
    store = _fake_keyring(monkeypatch)
    cfg = fx.ctx.load()
    pa1 = cfg.raw_roots["pa1"]
    (pa1 / "summary.md").write_text(f"Summary for {fixtures.OWNER}\nResting HR 52 bpm\n", encoding="utf-8")

    # Mark all existing PDFs as verified so only the Markdown file is pending
    rep_inv = inventory.scan(cfg)
    inventory.write(cfg, rep_inv.inventory)
    md_id = next(d for d, e in rep_inv.inventory.entries.items() if e.path == "summary.md")
    for doc_id, entry in rep_inv.inventory.entries.items():
        if doc_id != md_id:
            vpath = fx.data_root / "verified" / "pa" / f"{doc_id}.json"
            if not vpath.exists():
                vpath.parent.mkdir(parents=True, exist_ok=True)
                vpath.write_text(json.dumps({"doc_id": doc_id, "source_kind": entry.source_kind, "pages": entry.pages or 1}), encoding="utf-8")

    _, client = _make_client(fx)

    # Without a Gemini key, checkbox is shown and checked by default
    r_preview = client.get("/setup/run/extract")
    assert r_preview.status_code == 200
    assert 'name="text_as_note"' in r_preview.text
    assert 'id="extract-text-as-note" name="text_as_note" value="1" checked' in r_preview.text

    # With a Gemini key, checkbox is shown and unchecked by default
    store[(keystore.SERVICE, keystore.ACCOUNT)] = "AIzaValidTestKey0123456789"
    r_with_key = client.get("/setup/run/extract")
    assert 'id="extract-text-as-note" name="text_as_note" value="1">' in r_with_key.text
    store.clear()

    # Running with text_as_note=1 must never construct GeminiTranscriber
    monkeypatch.setattr(cli, "make_transcriber", lambda: (_ for _ in ()).throw(AssertionError("should not call Gemini")))
    r_post = client.post("/setup/run/extract", data=pressed(client, text_as_note="1"), headers=POST)
    assert r_post.status_code == 303
    assert r_post.headers["location"] == "/setup"

    after = client.get("/setup")
    assert "Extracted 1 file(s)" in after.text
    staged = json.loads((fx.data_root / "staging" / "pa" / f"{md_id}.json").read_text(encoding="utf-8"))
    assert staged["record"]["notes"][0]["section"] == "full_text"
    assert fixtures.OWNER not in staged["record"]["notes"][0]["text"]
