"""Tests for PR 5: [redacted] pill highlighting, quick-mask re-scrub, and AI scrubbed preview."""

from __future__ import annotations

import json
import re
import sqlite3
from html import unescape

import pytest
from fastapi.testclient import TestClient

from conftest import drawn
from diagnoser import (
    events, extract, inventory, rebuild, review_files, review_form, review_mask, review_queue, review_save,
    review_screen, rowdrop, rowdrop_page, rowkey,
)
from diagnoser.errors import UserError
from diagnoser.fixtures import OWNER, demo_fixtures, stage_review_demo
from diagnoser.inventory import sha256_file
from diagnoser.markdown_view import highlight_redacted_text, render_markdown
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import CSP, ServeState
from diagnoser.transcribe import FakeTranscriber

PORT = 8785
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}


def _client(fx, mode: str = "fixtures"):
    state = ServeState(ctx=fx.ctx, port=PORT, mode=mode)
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    if mode == "real":
        auth = client.get("/_auth", params={"t": state.new_token()})
        assert auth.status_code == 302
    return state, client


def _query_one(db_path, sql, params=()):
    conn = sqlite3.connect(db_path)
    try:
        return conn.execute(sql, params).fetchone()
    finally:
        conn.close()


def _events(fx, profile="pa"):
    folder = fx.data_root / "events" / profile
    if not folder.exists():
        return []
    return [
        json.loads(line)
        for p in sorted(folder.rglob("*.jsonl"))
        for line in p.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _write_verified(fx, profile: str, doc_id: str, extra: dict | None = None):
    path = review_files.verified_path(fx.data_root, profile, doc_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {
        "doc_id": doc_id,
        "source_kind": "digital",
        "doc_type": "visit_note",
        "doc_date": "2025-03-14",
        "pages": 1,
        "revision": 1,
        "machine": "desktop",
        "verified_at": "2026-01-01T00:00:00Z",
    } | (extra or {})
    path.write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")
    return path


def _stage_custom(fx, profile: str, doc_id: str, record: dict, *, status: str = "staged", checks=None):
    path = review_files.staging_path(fx.data_root, profile, doc_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "doc_id": doc_id,
        "profile": profile,
        "sha256": doc_id * 4,
        "status": status,
        "record": {"doc_id": doc_id, **record},
        "checks": checks or [],
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


# ---- 1. [redacted] pill highlighting & XSS / href safety -----------------------------------------


def test_markdown_and_highlight_wrap_redacted_safely_without_breaking_href_or_xss():
    md = [
        "# Visit for [redacted]",
        "",
        "Patient **[redacted]** called `[redacted]` and <script>alert(1)</script>.",
        "",
        "| Field | Value |",
        "| --- | --- |",
        "| Note | See [redacted] |",
        "",
        "[Portal [redacted] link](https://example.org/record?q=[redacted]&ok=1)",
        "[Bad](javascript:alert([redacted]))",
        "",
        "```",
        "code [redacted] <img src=x onerror=alert(1)>",
        "```",
    ]
    out = str(render_markdown(md))
    pill = '<mark class="redacted-pill">[redacted]</mark>'
    assert f"<h1>Visit for {pill}</h1>" in out
    assert f"<strong>{pill}</strong>" in out
    assert f"<code>{pill}</code>" in out
    assert f"<td>See {pill}</td>" in out
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in out
    assert "<script" not in out
    # Link label gets the pill, while href URL attribute is NEVER corrupted with <mark>
    assert 'href="https://example.org/record?q=[redacted]&amp;ok=1"' in out
    assert f'>Portal {pill} link</a>' in out
    assert 'href="javascript:' not in out
    # Fenced code block escapes HTML and highlights [redacted]
    assert f"<code>code {pill} &lt;img src=x onerror=alert(1)&gt;</code>" in out

    # highlight_redacted_text escapes HTML before wrapping
    plain = str(highlight_redacted_text('<b>[redacted]</b> & "quote"'))
    assert plain == f'&lt;b&gt;{pill}&lt;/b&gt; &amp; &#34;quote&#34;'


def test_review_screen_highlights_redacted_pills_and_preserves_raw_padding(fx):
    md_path = fx.cfg.raw_roots["pa1"] / "notes" / "clinic_note.md"
    md_path.parent.mkdir(exist_ok=True)
    md_path.write_text(
        "# Visit Summary\n\n"
        "Patient [redacted] doing well.\n\n"
        "Hemoglobin A1c 5.4 %\n",
        encoding="utf-8",
        newline="\n",
    )
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    sha = sha256_file(md_path)
    doc_id = sha[:16]
    rep = extract.run_extract(
        fx.cfg,
        FakeTranscriber({
            sha: {
                "doc_type": "visit_note",
                "doc_date": "2026-02-10",
                "notes": [{"line": 3, "section": "Summary", "text": f"Patient {OWNER} doing well."}],
            }
        }),
        [doc_id],
    )
    assert rep.staged == 1

    _, c = _client(fx)
    r = c.get(f"/review/pa/{doc_id}")
    assert r.status_code == 200
    assert r.headers["content-security-policy"] == CSP
    assert "<script" not in r.text
    pill = '<mark class="redacted-pill">[redacted]</mark>'
    assert f"<p>Patient {pill} doing well.</p>" in r.text
    assert "   1  # Visit Summary" in r.text
    assert f"   3  Patient {pill} doing well." in r.text
    assert f'<span class="nl">   3  Patient {pill} doing well.</span>' in r.text  # a wrapped line goes on beside its number
    assert "   5  Hemoglobin A1c 5.4 %" in r.text
    assert "personal detail(s) masked" in r.text
    # Mask box sits after the main form but posts with it (so typing in the rows is kept), and has autocomplete="off"
    assert "</form>" in r.text
    after_main_form = r.text.split("</form>", 1)[1]
    assert 'class="mask-box"' in after_main_form
    assert f'form="review-form" formaction="/review/pa/{doc_id}/mask"' in after_main_form
    assert 'name="term" form="review-form" autocomplete="off" spellcheck="false" writingsuggestions="false"' in after_main_form
    # The privacy attributes stay off the free-text notes beside it.
    notes = re.findall(r"<textarea[^>]*>", r.text)
    assert notes, "the note textareas are on the page"
    for tag in notes:
        assert "spellcheck" not in tag and "writingsuggestions" not in tag


# ---- 2. "Mask this everywhere" & clean re-scrub -------------------------------------------------


def test_mask_and_rescrub_validates_inputs(fx):
    with pytest.raises(UserError, match="Invalid profile"):
        review_mask.mask_and_rescrub(fx.data_root, "../bad", "Zoravex", "names", "desktop")
    with pytest.raises(UserError, match="isn't configured"):
        review_mask.mask_and_rescrub(fx.data_root, "zz", "Zoravex", "names", "desktop")
    with pytest.raises(UserError, match="kind of detail"):
        review_mask.mask_and_rescrub(fx.data_root, "pa", "Zoravex", "secrets", "desktop")
    with pytest.raises(UserError, match="at least 2 characters"):
        review_mask.mask_and_rescrub(fx.data_root, "pa", " x ", "names", "desktop")
    with pytest.raises(UserError, match="already redacted"):
        review_mask.mask_and_rescrub(fx.data_root, "pa", "[redacted]", "names", "desktop")
    with pytest.raises(UserError, match="one line"):
        review_mask.mask_and_rescrub(fx.data_root, "pa", "line1\nline2", "names", "desktop")


def test_mask_and_rescrub_updates_staged_draft_and_verified_docs_with_rowkey_lineage(fx):
    alias = "Zoravex"
    doc_staged = "a000000000000001"
    doc_ver = "b000000000000002"
    doc_reopen = "c000000000000003"

    _stage_custom(
        fx,
        "pa",
        doc_staged,
        {
            "source_kind": "digital",
            "doc_type": "visit_note",
            "doc_date": "2025-04-01",
            "pages": 1,
            "facility": f"{alias} Clinic",
            "notes": [{"page": 1, "section": "Plan", "text": f"Follow up with {alias} next month."}],
            "lab_results": [
                {"page": 1, "analyte_raw": f"{alias} Antigen", "value_raw": "5.0", "value_num": 5.0},
                {"page": 1, "analyte_raw": "TSH", "value_raw": "2.1", "value_num": 2.1},
            ],
        },
    )
    review_form.save_draft(
        fx.data_root,
        "pa",
        doc_staged,
        {
            "doc_type": "visit_note",
            "doc_date": "2025-04-01",
            "note-0-section": "Plan",
            "note-0-text": f"Draft note mentioning {alias}.",
            "lab-0-analyte_raw": f"{alias} Antigen",
            "lab-0-value_raw": "5.0",
            "lab-1-analyte_raw": "TSH",
            "lab-1-value_raw": "2.1",
        },
    )

    _write_verified(
        fx,
        "pa",
        doc_ver,
        {
            "facility": f"{alias} Hospital",
            "notes": [{"page": 1, "section": "Comment", "text": f"Signed by {alias}."}],
            "lab_results": [
                {"page": 1, "analyte_raw": "Hemoglobin A1c", "value_raw": "5.4", "value_num": 5.4, "unit_raw": "%"},
                {"page": 1, "analyte_raw": f"{alias} Panel", "value_raw": "9.0", "value_num": 9.0},
                {"page": 1, "analyte_raw": "TSH", "value_raw": "2.0", "value_num": 2.0, "unit_raw": "mIU/L"},
            ],
        },
    )
    # Record a row_key-based drop on row 2 (TSH) before masking drops row 1
    before_ver = json.loads(review_files.verified_path(fx.data_root, "pa", doc_ver).read_text(encoding="utf-8"))
    tsh_key = rowkey.keys(before_ver, "lab_results")[2]
    events.append(
        fx.data_root,
        "pa",
        "desktop",
        events.new(rowdrop.KIND, doc_id=doc_ver, table="lab_results", row=2, row_key=tsh_key, status="dropped"),
    )

    # Also test an active reopened doc whose verified record gets revised by mask_and_rescrub
    _write_verified(
        fx,
        "pb",
        doc_reopen,
        {
            "conditions": [{"page": 1, "label": f"History of {alias} exposure", "status": "active"}],
        },
    )
    review_save.reopen(fx.data_root, "pb", doc_reopen, "desktop")

    res = review_mask.mask_and_rescrub(fx.data_root, "pa", alias, "names", "desktop", now="2026-12-07T12:00:00Z")
    assert res == {"staged_updated": 2, "verified_updated": 2, "emptied": []}

    # identities.json updated & deduplicated
    ids = json.loads((fx.data_root / "private" / "identities.json").read_text(encoding="utf-8"))
    assert alias in ids["profiles"]["pa"]["names"]
    res_dup = review_mask.mask_and_rescrub(fx.data_root, "pa", f"  {alias}  ", "names", "desktop")
    assert res_dup == {"staged_updated": 0, "verified_updated": 0, "emptied": []}

    # Staged doc & active draft preserved with updated record hash and blanked lab row 0
    st = json.loads(review_files.staging_path(fx.data_root, "pa", doc_staged).read_text(encoding="utf-8"))
    assert st["record"]["facility"] == "[redacted] Clinic"
    assert st["record"]["notes"][0]["text"] == "Follow up with [redacted] next month."
    assert "analyte_raw" not in st["record"]["lab_results"][0]
    assert any(c["kind"] == "identity_in_row" and c["index"] == 0 for c in st["checks"])
    assert st["review"]["record"] == review_files.record_hash(st["record"])
    assert st["review"]["draft"]["note-0-text"] == "Draft note mentioning [redacted]."
    assert st["review"]["draft"]["lab-0-analyte_raw"] == ""
    assert review_screen.screen(fx.data_root, "pa", doc_staged)["has_draft"] is True

    # Verified doc bumped to rev 2, dropped offending lab row 1, kept valid schema, and traced TSH drop!
    after_ver = json.loads(review_files.verified_path(fx.data_root, "pa", doc_ver).read_text(encoding="utf-8"))
    assert after_ver["revision"] == 2
    assert after_ver["facility"] == "[redacted] Hospital"
    assert after_ver["notes"][0]["text"] == "Signed by [redacted]."
    assert [r["analyte_raw"] for r in after_ver["lab_results"]] == ["Hemoglobin A1c", "TSH"]
    rev_evs = [e for e in _events(fx, "pa") if e["kind"] == "document_revised" and e["doc_id"] == doc_ver]
    assert len(rev_evs) == 1
    assert rev_evs[0]["from"] == rowkey.stamp(before_ver)
    assert rev_evs[0]["to"] == rowkey.stamp(after_ver)
    assert "lab_results" in rev_evs[0]["rows"]
    assert rowdrop.dropped(fx.data_root, "pa", doc_ver) == {"lab_results": {1}}  # TSH shifted from index 2 to 1

    # Reopened staging file stayed synced so verify works cleanly
    st_reopen = json.loads(review_files.staging_path(fx.data_root, "pb", doc_reopen).read_text(encoding="utf-8"))
    assert st_reopen["reopened"]["from_revision"] == 2
    assert len(st_reopen["revisions"]) == 1 and st_reopen["revisions"][0]["revision"] == 1
    assert st_reopen["record"]["conditions"][0]["label"] == "History of [redacted] exposure"
    review_save.verify(fx.data_root, "pb", doc_reopen, {"cond-0-label": "History of [redacted] exposure"}, "desktop")
    assert json.loads(review_files.verified_path(fx.data_root, "pb", doc_reopen).read_text(encoding="utf-8"))["revision"] == 3


def test_mask_and_rescrub_blocks_auto_drop_when_verified_lab_row_is_pinned(fx):
    alias = "Kestreltag"
    doc_pinned = "d000000000000004"
    _write_verified(
        fx,
        "pa",
        doc_pinned,
        {
            "lab_results": [
                {"page": 1, "analyte_raw": f"{alias} Assay", "value_raw": "3.1", "value_num": 3.1},
                {"page": 1, "analyte_raw": "TSH", "value_raw": "2.2", "value_num": 2.2},
            ],
        },
    )
    # Positional decision on row 1 pins row 0 against auto-drop
    events.append(
        fx.data_root,
        "pa",
        "desktop",
        events.new("dedup_override", decision="separate", a={"doc_id": doc_pinned, "row": 1}, b={"doc_id": "e" * 16, "row": 0}),
    )
    before = review_files.verified_path(fx.data_root, "pa", doc_pinned).read_text(encoding="utf-8")

    with pytest.raises(UserError, match=r"by position.*Reopen the record to correct it manually"):
        review_mask.mask_and_rescrub(fx.data_root, "pa", alias, "names", "desktop")

    # identities.json WAS saved, while the pinned verified file stayed unchanged
    ids = json.loads((fx.data_root / "private" / "identities.json").read_text(encoding="utf-8"))
    assert alias in ids["profiles"]["pa"]["names"]
    assert review_files.verified_path(fx.data_root, "pa", doc_pinned).read_text(encoding="utf-8") == before


def test_mask_and_rescrub_reopened_doc_with_active_draft_remaps_lab_rows_and_preserves_page_dropped_lineage(fx):
    alias = "Vesperin"
    doc_id = "d100000000000001"
    _write_verified(
        fx,
        "pa",
        doc_id,
        {
            "lab_results": [
                {"page": 1, "analyte_raw": f"{alias} Assay", "value_raw": "5.0", "value_num": 5.0},
                {"page": 1, "analyte_raw": "TSH", "value_raw": "2.1", "value_num": 2.1, "unit_raw": "mIU/L"},
            ],
        },
    )
    # Row-key drop on row 1 (TSH) before reopening
    assert rowdrop_page.act(fx.data_root, "pa", doc_id, {"action": "drop", "table": "lab_results", "row": "1"}, "desktop") == "row_dropped"
    review_save.reopen(fx.data_root, "pa", doc_id, "desktop")
    # Save an active draft touching row 0 and row 1
    review_form.save_draft(
        fx.data_root,
        "pa",
        doc_id,
        {
            "doc_type": "visit_note",
            "doc_date": "2025-03-14",
            "lab-0-analyte_raw": f"{alias} Assay",
            "lab-0-value_raw": "5.0",
            "lab-1-analyte_raw": "TSH",
            "lab-1-value_raw": "2.2",
            "lab-1-unit_raw": "mIU/L",
        },
    )

    res = review_mask.mask_and_rescrub(fx.data_root, "pa", alias, "names", "desktop")
    assert res["verified_updated"] == 1

    # Screen keeps active draft remapped to index 0 and page_dropped aligned on TSH
    scr = review_screen.screen(fx.data_root, "pa", doc_id)
    assert scr["has_draft"] is True
    assert len(scr["labs"]) == 1
    assert scr["labs"][0]["values"]["analyte_raw"] == "TSH"
    assert scr["labs"][0]["values"]["value_raw"] == "2.2"
    assert scr["labs"][0]["page_dropped"] is True
    assert rowdrop.dropped(fx.data_root, "pa", doc_id) == {"lab_results": {0}}

    # Verifying the reopened doc preserves revision lineage and row_dropped on TSH
    review_save.verify(
        fx.data_root,
        "pa",
        doc_id,
        {
            "doc_type": "visit_note",
            "doc_date": "2025-03-14",
            "lab-0-analyte_raw": "TSH",
            "lab-0-value_raw": "2.2",
            "lab-0-unit_raw": "mIU/L",
        },
        "desktop",
    )
    ver = json.loads(review_files.verified_path(fx.data_root, "pa", doc_id).read_text(encoding="utf-8"))
    assert ver["revision"] == 3
    assert rowdrop.dropped(fx.data_root, "pa", doc_id) == {"lab_results": {0}}


def test_post_mask_auto_rebuilds_unpinned_verified_doc_even_when_another_doc_hits_pin_error(fx):
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    stage_review_demo(fx)
    doc_staged = sha256_file(fx.files["letterhead"])[:16]
    alias = "Zephralon"
    doc_a = "f100000000000001"
    doc_b = "f200000000000002"

    _write_verified(fx, "pa", doc_a, {"notes": [{"page": 1, "section": "Note", "text": f"Unpinned {alias}"}]})
    _write_verified(
        fx,
        "pa",
        doc_b,
        {
            "lab_results": [
                {"page": 1, "analyte_raw": f"{alias} Panel", "value_raw": "3.1", "value_num": 3.1},
                {"page": 1, "analyte_raw": "TSH", "value_raw": "2.2", "value_num": 2.2},
            ],
        },
    )
    events.append(
        fx.data_root,
        "pa",
        "desktop",
        events.new("dedup_override", decision="separate", a={"doc_id": doc_b, "row": 1}, b={"doc_id": "e" * 16, "row": 0}),
    )
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    assert _query_one(fx.ctx.cache_db, "SELECT text FROM notes WHERE doc_id = ?", (doc_a,)) == (f"Unpinned {alias}",)

    _, c = _client(fx, mode="fixtures")
    r = c.post(f"/review/pa/{doc_staged}/mask", data={"term": alias, "field": "names"} | drawn(fx.data_root, doc_staged), headers=POST)
    assert r.status_code == 422
    assert "Reopen the record to correct it manually" in r.text
    assert alias not in r.text
    # doc_b was left unchanged, while doc_a was updated and the database has it
    assert json.loads(review_files.verified_path(fx.data_root, "pa", doc_b).read_text(encoding="utf-8"))["revision"] == 1
    assert json.loads(review_files.verified_path(fx.data_root, "pa", doc_a).read_text(encoding="utf-8"))["notes"][0]["text"] == "Unpinned [redacted]"
    assert _query_one(fx.ctx.cache_db, "SELECT text FROM notes WHERE doc_id = ?", (doc_a,)) == ("Unpinned [redacted]",)


def test_post_mask_route_security_auto_rebuild_and_zero_term_leak(fx):
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    stage_review_demo(fx)
    doc1 = sha256_file(fx.files["letterhead"])[:16]
    secret_term = "Xyzzymask99"

    # Put secret_term in a staged note on doc1 and in a verified doc note
    spath = review_files.staging_path(fx.data_root, "pa", doc1)
    st = json.loads(spath.read_text(encoding="utf-8"))
    st["record"]["notes"] = [{"page": 1, "section": "Note", "text": f"Ref {secret_term}"}]
    spath.write_text(json.dumps(st, indent=2), encoding="utf-8")

    doc_ver = "e000000000000005"
    _write_verified(fx, "pa", doc_ver, {"notes": [{"page": 1, "section": "Note", "text": f"Verified {secret_term}"}]})

    # Real mode enforces session cookie & Origin
    _, real_c = _client(fx, mode="real")
    assert real_c.post(f"/review/pa/{doc1}/mask", data={"term": secret_term, "field": "names"}).status_code == 403
    real_c.cookies.clear()
    assert real_c.post(f"/review/pa/{doc1}/mask", data={"term": secret_term, "field": "names"}, headers=POST).status_code == 403

    # Fixtures mode POST succeeds, auto-rebuilds, and leaks zero term in URL/notice/HTML/logs
    _, c = _client(fx, mode="fixtures")
    r = c.post(
        f"/review/pa/{doc1}/mask",
        data={"term": secret_term, "field": "names"} | drawn(fx.data_root, doc1),
        headers=POST,
    )
    assert r.status_code == 303
    loc = r.headers["location"]
    assert loc == f"/review/pa/{doc1}?msg=masked_saved"
    assert secret_term not in loc

    page = c.get(loc)
    assert page.status_code == 200
    assert page.headers["content-security-policy"] == CSP
    assert "<script" not in page.text
    assert secret_term not in page.text
    assert "Now hidden in 2 papers Diagnoser had already read." in page.text
    assert _query_one(fx.ctx.cache_db, "SELECT text FROM notes WHERE doc_id = ?", (doc_ver,)) == ("Verified [redacted]",)

    # Error responses also never leak term
    r_bad = c.post(f"/review/pa/{doc1}/mask", data={"term": "X", "field": "names"} | drawn(fx.data_root, doc1), headers=POST)
    assert r_bad.status_code == 422
    assert "at least 2 characters" in r_bad.text
    for log_file in fx.ctx.logs_dir.glob("*"):
        assert secret_term not in log_file.read_text(encoding="utf-8", errors="replace")


def test_post_mask_keeps_what_was_typed_in_the_rows_masked_by_the_same_rules(fx):
    doc = "d000000000000004"
    term = "Quillbrand"
    _stage_custom(fx, "pa", doc, {
        "source_kind": "digital", "doc_type": "visit_note", "doc_date": "2025-04-01", "pages": 1,
        "notes": [{"page": 1, "section": "Plan", "text": "Follow up next month."}],
        "lab_results": [
            {"page": 1, "analyte_raw": "Glucose", "value_raw": "5.0", "value_num": 5.0},
            {"page": 1, "analyte_raw": "TSH", "value_raw": "2.1", "value_num": 2.1},
        ],
    })
    typed = {
        "doc_type": "visit_note", "doc_date": "2025-04-01",
        "note-0-section": "Plan", "note-0-text": f"Call {term} about the results.",
        "lab-0-analyte_raw": "Glucose", "lab-0-value_raw": "5.4",
        "lab-1-analyte_raw": f"{term} TSH", "lab-1-value_raw": "2.1",
    }
    _, c = _client(fx, mode="fixtures")

    # Enter in "Text to mask" presses the review form's hidden Save draft: the text stays in its box, nothing is masked.
    r = c.post(f"/review/pa/{doc}", data=typed | {"action": "draft", "term": term, "field": "names"} | drawn(fx.data_root, doc), headers=POST)
    assert r.status_code == 200
    assert "Nothing is masked yet" in r.text
    assert f'value="{term}"' in r.text
    assert term not in (fx.data_root / "private" / "identities.json").read_text(encoding="utf-8")

    r = c.post(f"/review/pa/{doc}/mask", data=typed | {"action": "mask", "term": term, "field": "names"} | drawn(fx.data_root, doc), headers=POST)
    assert r.status_code == 303
    assert term not in r.headers["location"]
    draft = review_files.load(fx.data_root, "pa", doc)["review"]["draft"]
    assert draft["lab-0-value_raw"] == "5.4"  # the typing is kept
    assert draft["note-0-text"] == "Call [redacted] about the results."  # and masked like a saved draft
    assert draft["lab-1-analyte_raw"] == "[redacted] TSH" and not any(term in v for v in draft.values() if isinstance(v, str))
    page = c.get(r.headers["location"])
    assert term not in page.text and 'value="5.4"' in page.text


def test_post_mask_from_an_outdated_page_masks_nothing_and_shows_the_typing(fx, monkeypatch):
    doc = "d000000000000005"
    _stage_custom(fx, "pa", doc, {"source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-04-01", "pages": 1,
                                  "lab_results": [{"page": 1, "analyte_raw": "Glucose", "value_raw": "5.0", "value_num": 5.0}]})
    ids = (fx.data_root / "private" / "identities.json").read_text(encoding="utf-8")
    _, c = _client(fx, mode="fixtures")
    typed = {"lab-0-analyte_raw": "Glucose", "lab-0-value_raw": "5.7", "action": "mask", "term": "Quillbrand", "field": "names"}
    r = c.post(f"/review/pa/{doc}/mask", data=typed | {"drawn_from": "0" * 64}, headers=POST)
    assert r.status_code == 409 and "Nothing was masked either" in r.text and 'value="5.7"' in r.text
    assert (fx.data_root / "private" / "identities.json").read_text(encoding="utf-8") == ids
    assert "review" not in review_files.load(fx.data_root, "pa", doc)

    # A draft that can't be written: nothing is masked, and the typing is shown again.
    def fail(*a, **k):
        raise OSError("disk")
    monkeypatch.setattr(review_form, "save_draft", fail)
    r = c.post(f"/review/pa/{doc}/mask", data=typed | drawn(fx.data_root, doc), headers=POST)
    assert r.status_code == 422 and "a file couldn't be written" in unescape(r.text) and 'value="5.7"' in r.text
    assert (fx.data_root / "private" / "identities.json").read_text(encoding="utf-8") == ids


# ---- 3. "See what AI sees" scrubbed preview ----------------------------------------------------


def test_ai_preview_hides_sensitive_fields_drops_rows_and_handles_corrupt_cache(fx):
    # Ensure profile pa has birth_date set in profiles.toml so AgentScrubber masks DOB
    p_path = fx.data_root / "private" / "profiles.toml"
    p_path.write_text(
        p_path.read_text(encoding="utf-8").replace('birth_year = 1979', 'birth_year = 1979\nbirth_date = 1979-04-17'),
        encoding="utf-8",
    )
    # Pick a verified doc from fx (digital) and enrich it with facility, clinician, follow-up reason, and profile name
    doc_id = next(p.stem for p in (fx.data_root / "verified" / "pa").glob("*.json") if not p.name.startswith("._"))
    vpath = review_files.verified_path(fx.data_root, "pa", doc_id)
    rec = json.loads(vpath.read_text(encoding="utf-8"))
    rec["facility"] = "Hidden Clinic"
    rec["clinician"] = "Dr. Secret"
    rec["notes"] = [{"page": 1, "section": "Note", "text": f"Patient {OWNER} born 04/17/1979."}]
    rec["follow_ups"] = [{"page": 1, "text": "Repeat lipid panel", "due_by": "2025-06-14", "status": "closed", "reason": "Private reason"}]
    vpath.write_text(json.dumps(rec, indent=2) + "\n", encoding="utf-8")

    # Drop row 1 (LDL cholesterol) via rowdrop BEFORE rebuilding -> cache is absent/stale
    rowdrop_page.act(fx.data_root, "pa", doc_id, {"action": "drop", "table": "lab_results", "row": "1"}, "desktop")

    _, c = _client(fx)

    # 404 when verified file doesn't exist
    assert c.get(f"/review/pa/{'0' * 16}/ai-view").status_code == 404
    assert c.get(f"/review/pb/{doc_id}/ai-view").status_code == 404

    # Without cache_db, live projection still drops row 1, hides facility/clinician/sha256/path/reason, and scrubs OWNER + DOB
    r_nocache = c.get(f"/review/pa/{doc_id}/ai-view")
    assert r_nocache.status_code == 200
    assert r_nocache.headers["content-security-policy"] == CSP
    assert "<script" not in r_nocache.text
    body_nc = unescape(r_nocache.text)
    main_nc = body_nc.split("<main", 1)[1]
    assert "Hidden Clinic" not in main_nc
    assert "Dr. Secret" not in main_nc
    assert OWNER not in main_nc
    assert "04/17/1979" not in main_nc
    assert "Private reason" not in main_nc
    assert "LDL cholesterol" not in main_nc
    assert "Hemoglobin A1c" in main_nc
    assert "2025-03-14 Lab results.pdf" not in main_nc
    assert '<mark class="redacted-pill">[redacted]</mark>' in r_nocache.text

    # Corrupt cache_db falls back cleanly without 500/503 and still omits dropped row
    fx.ctx.cache_db.parent.mkdir(parents=True, exist_ok=True)
    fx.ctx.cache_db.write_bytes(b"not a sqlite database")
    r_corrupt = c.get(f"/review/pa/{doc_id}/ai-view")
    assert r_corrupt.status_code == 200
    assert "LDL cholesterol" not in r_corrupt.text
    assert "Hemoglobin A1c" in r_corrupt.text

    # After rebuild, cache-backed ai-view matches and links appear on /trends, /rows, and reopened /review
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    r_cached = c.get(f"/review/pa/{doc_id}/ai-view")
    assert r_cached.status_code == 200
    assert "LDL cholesterol" not in r_cached.text
    assert "un-rebuilt" not in r_cached.text

    assert f'href="/review/pa/{doc_id}/ai-view"' in c.get("/trends?profile=pa").text
    assert f'href="/review/pa/{doc_id}/ai-view"' in c.get(f"/review/pa/{doc_id}/rows").text
    review_save.reopen(fx.data_root, "pa", doc_id, "desktop")
    assert f'href="/review/pa/{doc_id}/ai-view"' in c.get(f"/review/pa/{doc_id}").text


def test_fixtures_smoke_check_review_privacy_and_ai_view(tmp_path):
    fx = demo_fixtures(tmp_path)
    _, c = _client(fx, mode="fixtures")

    trends = c.get("/trends")
    assert trends.status_code == 200
    assert "/ai-view" in trends.text
    assert trends.headers["content-security-policy"] == CSP

    doc_ver = "d000000000000001"
    ai_view = c.get(f"/review/pa/{doc_ver}/ai-view")
    assert ai_view.status_code == 200
    assert ai_view.headers["content-security-policy"] == CSP
    assert "<script" not in ai_view.text
    assert "Hemoglobin A1c" in ai_view.text

    rows_page = c.get(f"/review/pa/{doc_ver}/rows")
    assert rows_page.status_code == 200
    assert f'href="/review/pa/{doc_ver}/ai-view"' in rows_page.text

    q_page = c.get("/review")
    assert q_page.status_code == 200
    doc_staged = review_queue.queue(fx.data_root)[0]
    rev_page = c.get(f"/review/{doc_staged[0]}/{doc_staged[1]}")
    assert rev_page.status_code == 200
    assert 'class="mask-box"' in rev_page.text
    assert rev_page.headers["content-security-policy"] == CSP
