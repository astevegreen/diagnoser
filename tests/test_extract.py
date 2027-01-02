"""`diagnoser extract` on the digital fixtures (PLAN §6 M1.2, §7 Extraction golden tests).

The transcriber is a fake that replays recorded replies by file hash; the
recordings below are what a correct transcription of each synthetic PDF says.
The checks run against the PDFs' real text layers.
"""

import json
import socket

import httpx
import pytest
from conftest import confirm_settings

from diagnoser import cli, extract, inventory, sending
from diagnoser.checks import Check, check_flags, check_lab_rows
from diagnoser.fixtures import PHONE, OWNER
from diagnoser.inventory import sha256_file
from diagnoser.transcribe import DEFAULT_MODEL, FakeTranscriber

LABS = [
    {"page": 1, "analyte": "Hemoglobin A1c", "value": "5.4", "unit": "%", "ref_range": "4.0-5.6"},
    {"page": 1, "analyte": "LDL cholesterol", "value": "112", "unit": "mg/dL", "ref_range": "<100", "flag": "H"},
    {"page": 1, "analyte": "TSH", "value": "2.1", "unit": "mIU/L", "ref_range": "0.4-4.0"},
]
PANEL = [
    {"page": 1, "analyte": "AST", "value": "31", "unit": "U/L", "ref_range": "10-40"},
    {"page": 1, "analyte": "ALT", "value": "44", "unit": "U/L", "ref_range": "7-56"},
    {"page": 1, "analyte": "Alkaline phosphatase", "value": "82", "unit": "U/L", "ref_range": "44-147"},
    {"page": 1, "analyte": "Creatinine", "value": "0.98", "unit": "mg/dL", "ref_range": "0.74-1.35"},
    {"page": 1, "analyte": "Glucose, fasting", "value": "91", "unit": "mg/dL", "ref_range": "70-99"},
]


def _reply(labs, **extra):
    return {"doc_type": "lab_report", "doc_date": "2025-03-14", "lab_results": labs, **extra}


# fixture key -> a correct transcription of that PDF's results (a follow-up it also prints is left out)
RECORDINGS = {
    "digital": _reply(LABS),
    "nfd": _reply(LABS),
    "spouse": _reply(LABS),
    "letterhead": _reply(PANEL, doc_type="lab_panel"),
}


@pytest.fixture
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a test opened a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)
    monkeypatch.setattr(socket, "getaddrinfo", refuse)


@pytest.fixture
def efx(fx, no_network):
    """The fixtures inventoried, as the owner's `inventory` run leaves them."""
    rep = inventory.scan(fx.cfg)
    inventory.write(fx.cfg, rep.inventory)
    return fx


def _fake(fx, recordings=None, model="fake"):
    recs = recordings or RECORDINGS
    return FakeTranscriber({sha256_file(fx.files[k]): v for k, v in recs.items()}, model=model)


def _doc_id(fx, key):
    return sha256_file(fx.files[key])[:16]


def _staged(fx, key, profile="pa"):
    return json.loads((fx.data_root / "staging" / profile / f"{_doc_id(fx, key)}.json").read_text(encoding="utf-8"))


def _unverify(fx):
    for p in (fx.data_root / "verified" / "pa").glob("*.json"):
        p.unlink()


# ---- golden tests, one per digital fixture ----------------------------------------


@pytest.mark.parametrize(("key", "profile"), [("digital", "pa"), ("nfd", "pa"), ("spouse", "pb")])
def test_golden_lab_report(efx, key, profile):
    _unverify(efx)
    rep = extract.run_extract(efx.cfg, _fake(efx), [_doc_id(efx, key)])
    assert (rep.staged, rep.skipped) == (1, {})
    s = _staged(efx, key, profile)
    assert s["status"] == "staged" and s["profile"] == profile and s["checks"] == []
    rec = s["record"]
    assert rec["source_kind"] == "digital" and rec["pages"] == 1 and rec["extractor_version"] == "extract-8+fake"
    a1c, ldl, tsh = rec["lab_results"]
    assert (a1c["value_num"], a1c["ref_low"], a1c["ref_high"], a1c["unit_raw"]) == (5.4, 4.0, 5.6, "%")
    assert (ldl["value_num"], ldl.get("ref_low"), ldl["ref_high"], ldl["flag"]) == (112, None, 100, "H")
    assert tsh["value_raw"] == "2.1" and "value_text" not in tsh


def test_golden_letterhead_panel(efx):
    rep = extract.run_extract(efx.cfg, _fake(efx), [_doc_id(efx, "letterhead")])
    assert rep.staged == 1, rep.problems
    s = _staged(efx, "letterhead")
    assert s["checks"] == []
    vals = [(r["analyte_raw"], r["value_num"]) for r in s["record"]["lab_results"]]
    assert vals == [("AST", 31), ("ALT", 44), ("Alkaline phosphatase", 82), ("Creatinine", 0.98), ("Glucose, fasting", 91)]


def test_a_staged_record_loads_as_a_verified_one_would(efx):
    """The staged `record` passes the same check the verified files do (records.py)."""
    from diagnoser.records import check_document

    extract.run_extract(efx.cfg, _fake(efx), [_doc_id(efx, "letterhead")])
    s = _staged(efx, "letterhead")
    check_document(s["doc_id"], s["record"])


# ---- the checks catch misreads ------------------------------------------------------


def test_ast_and_alt_swapped_are_caught(efx):
    swapped = [dict(r) for r in PANEL]
    swapped[0]["value"], swapped[1]["value"] = "44", "31"
    extract.run_extract(efx.cfg, _fake(efx, {"letterhead": _reply(swapped)}), [_doc_id(efx, "letterhead")])
    kinds = {(c["index"], c["kind"]) for c in _staged(efx, "letterhead")["checks"]}
    assert {(0, "value_from_other_row"), (1, "value_from_other_row")} <= kinds
    assert (0, "out_of_range") in kinds  # ALT's 44 read as AST's is above AST's range, too


def test_a_reference_bound_read_as_the_result_is_caught(efx):
    misread = [dict(r) for r in LABS]
    misread[1]["value"] = "100"
    rep = extract.run_extract(efx.cfg, _fake(efx, {"nfd": _reply(misread)}), [_doc_id(efx, "nfd")])
    assert {"value_is_ref_bound": 1}.items() <= rep.checks.items()
    assert {"index": 1, "page": 1, "table": "lab_results", "kind": "value_is_ref_bound"} in _staged(efx, "nfd")["checks"]


def test_a_value_on_no_row_and_a_name_off_the_page_are_caught(efx):
    wrong = [dict(r) for r in LABS]
    wrong[0]["value"] = "7.7"
    wrong[2]["analyte"] = "Ferritin"
    extract.run_extract(efx.cfg, _fake(efx, {"nfd": _reply(wrong)}), [_doc_id(efx, "nfd")])
    kinds = {(c["index"], c["kind"]) for c in _staged(efx, "nfd")["checks"]}
    assert {(0, "value_not_on_row"), (2, "test_name_not_on_page")} <= kinds


def test_flags_are_checked_against_the_ranges():
    rows = [
        {"page": 1, "value": "112", "ref_range": "<100"},  # high, no printed flag
        {"page": 1, "value": "5.4", "ref_range": "4.0-5.6", "flag": "L"},  # printed L, inside the range
        {"page": 1, "value": "3.1", "ref_range": "3.5-5.0", "flag": "L"},  # agrees
        {"page": 1, "value": "<0.5", "ref_range": "<5.0"},  # a comparator inside the range
        {"page": 1, "value": "positive", "ref_range": "negative"},  # can't tell: no check
    ]
    assert check_flags(rows) == [Check("lab_results", 0, 1, "out_of_range"), Check("lab_results", 1, 1, "flag_disagrees")]


def test_a_page_with_no_words_is_a_check_not_a_crash():
    assert check_lab_rows([{"page": 2, "analyte": "TSH", "value": "2.1"}], {1: []}) == [Check("lab_results", 0, 2, "page_has_no_words")]


# ---- the run: cache, skips, scrubbing ---------------------------------------------


def test_a_second_run_uses_the_cache_and_keeps_review_progress(efx):
    fake = _fake(efx)
    doc = _doc_id(efx, "letterhead")
    extract.run_extract(efx.cfg, fake, [doc])
    path = efx.data_root / "staging" / "pa" / f"{doc}.json"
    s = json.loads(path.read_text(encoding="utf-8"))
    s["review"] = {"field": 3}
    path.write_text(json.dumps(s), encoding="utf-8")
    rep = extract.run_extract(efx.cfg, fake, [doc])
    assert (rep.staged, rep.cached, len(fake.calls)) == (1, 1, 1)
    assert json.loads(path.read_text(encoding="utf-8"))["review"] == {"field": 3}


def test_the_full_run_stages_recorded_documents_and_skips_the_rest(efx):
    rep = extract.run_extract(efx.cfg, _fake(efx), )
    assert rep.staged == 3  # nfd, spouse, letterhead; the digital one is already verified
    assert rep.skipped["already verified"] == 1
    assert rep.skipped["no profile yet; assign it on the page"] == 1  # the household visit
    assert rep.skipped[extract.UNDECIDED_PICTURE] == 1  # the photo
    # the scans and the packet reach the transcriber, which has no recording for them here
    assert sum(n for k, n in rep.skipped.items() if "no recording" in k) >= 4
    assert "not a readable document" in rep.skipped
    for line in extract.summary(rep):
        assert ".pdf" not in line


def test_a_paper_given_to_another_person_while_it_is_read_is_not_filed_under_the_first(efx):
    nfd = _doc_id(efx, "nfd")

    class Moving(FakeTranscriber):
        def transcribe(self, request):
            reply = super().transcribe(request)
            path = efx.data_root / "private" / "inventory.json"  # the owner gives it to the other person while Gemini reads it
            inv = inventory.Inventory.load_or_empty(path)
            inv.entries[nfd].profile = "pb"
            path.write_text(inv.to_json(), encoding="utf-8")
            return reply

    rep = extract.run_extract(efx.cfg, Moving({sha256_file(efx.files["nfd"]): RECORDINGS["nfd"]}), [nfd])
    assert rep.staged == 0 and rep.skipped == {sending.MOVED_MEANWHILE: 1}
    assert not extract.is_staged(efx.data_root, nfd)  # only the reply is kept, as a cache: nothing waits on Review
    rep = extract.run_extract(efx.cfg, _fake(efx), [nfd])  # read again, it is filed under the person it was given to
    assert rep.staged == 1 and _staged(efx, "nfd", "pb")["profile"] == "pb"


def test_a_changed_or_missing_file_is_skipped(efx):
    nfd, letterhead = _doc_id(efx, "nfd"), _doc_id(efx, "letterhead")
    efx.files["letterhead"].write_bytes(efx.files["letterhead"].read_bytes() + b"\n%changed")
    efx.files["nfd"].unlink()
    rep = extract.run_extract(efx.cfg, FakeTranscriber({}), [nfd, letterhead, "0" * 16])
    assert rep.skipped == {
        "file not found; run the inventory again": 1,
        "file changed since the inventory; run the inventory again": 1,
        "not in the inventory": 1,
    }


def test_free_text_is_scrubbed_and_nothing_planted_reaches_the_record(efx):
    reply = _reply(
        LABS,
        notes=[{"page": 1, "section": "header", "text": f"Patient: {OWNER}. Phone {PHONE}."}],
        follow_ups=[{"page": 1, "text": f"Call {OWNER} with results", "due_by": "2025-04-01"}],
        med_mentions=[{"page": 1, "name_raw": "atorvastatin", "sig_raw": f"take nightly, per {OWNER}"}],
        facility="Example Diagnostics",
    )
    extract.run_extract(efx.cfg, _fake(efx, {"nfd": reply}), [_doc_id(efx, "nfd")])
    s = _staged(efx, "nfd")
    outside = json.dumps({k: v for k, v in s.items() if k != "transcripts"}, ensure_ascii=False).lower()
    for planted in efx.planted:
        assert planted.lower() not in outside, planted
    assert s["record"]["facility"] == "Example Diagnostics"
    assert s["record"]["med_mentions"][0]["name_raw"] == "atorvastatin"


def test_a_text_result_is_scrubbed_in_value_raw_too(efx):
    labs = [*LABS, {"page": 1, "analyte": "Comment", "value": f"called {OWNER} with results", "unit": None, "ref_range": None}]
    rep = extract.run_extract(efx.cfg, _fake(efx, {"nfd": _reply(labs)}), [_doc_id(efx, "nfd")])
    assert rep.staged == 1, rep.problems
    comment = _staged(efx, "nfd")["record"]["lab_results"][-1]
    assert comment["value_raw"] == comment["value_text"] == "called [redacted] with results"
    assert _staged(efx, "nfd")["record"]["lab_results"][0]["value_raw"] == "5.4"  # a number is never scrubbed


@pytest.mark.parametrize("field, value", [("analyte", "Panel 123-45-6789"), ("analyte", f"{OWNER} panel"), ("unit", f"per {OWNER}")])
def test_an_identifier_in_a_lab_row_blanks_and_flags_that_row(efx, field, value):
    # A test name or unit isn't free text, so it isn't scrubbed; the row is blanked and flagged instead (owner, 1 Dec 2026).
    labs = [dict(LABS[0], **{field: value}), *LABS[1:]]
    rep = extract.run_extract(efx.cfg, _fake(efx, {"nfd": _reply(labs)}), [_doc_id(efx, "nfd")])
    assert rep.staged == 1 and rep.checks.get("identity_in_row") == 1, rep.problems  # the summary counts it
    staged = _staged(efx, "nfd")
    row = staged["record"]["lab_results"][0]
    assert not {"analyte_raw", "unit_raw", "value_raw", "value_num"} & row.keys() and row["page"] == 1
    assert {"table": "lab_results", "index": 0, "page": 1, "kind": "identity_in_row"} in staged["checks"]
    assert staged["record"]["lab_results"][1]["analyte_raw"] == LABS[1]["analyte"]  # the other rows are untouched
    outside = json.dumps({k: v for k, v in staged.items() if k != "transcripts"}).lower()
    assert "123-45-6789" not in outside and OWNER.lower() not in outside


def test_a_flagged_row_must_be_dropped_before_verifying(efx):
    from diagnoser import review_files, review_save, review_screen, review_words
    from diagnoser.errors import UserError

    labs = [dict(LABS[0], analyte="Panel 123-45-6789"), *LABS[1:]]
    doc = _doc_id(efx, "nfd")
    extract.run_extract(efx.cfg, _fake(efx, {"nfd": _reply(labs)}), [doc])
    m = review_screen.screen(efx.data_root, "pa", doc)
    assert m["first_check"] == 0 and any("tick Drop" in c for c in m["labs"][0]["checks"])
    form = {f: m["doc"][f] for f in review_words.DOC_FIELDS}
    for lab in m["labs"]:
        form |= {f"lab-{lab['i']}-{f}": v for f, v in lab["values"].items()}
    with pytest.raises(UserError, match="no test name"):
        review_save.verify(efx.data_root, "pa", doc, form, "desktop")
    review_save.verify(efx.data_root, "pa", doc, form | {"lab-0-drop": "on"}, "desktop")
    verified = json.loads(review_files.verified_path(efx.data_root, "pa", doc).read_text(encoding="utf-8"))
    assert len(verified["lab_results"]) == len(LABS) - 1


def test_an_identifier_outside_a_lab_row_still_stages_nothing(efx):
    # Free text is scrubbed; an identifier that survives anywhere but a lab row's unscrubbed fields refuses the document.
    rep = extract.run_extract(efx.cfg, _fake(efx, {"nfd": _reply(LABS, imaging_studies=[
        {"page": 1, "modality": "XR", "region": "Panel 123-45-6789"}])}), [_doc_id(efx, "nfd")])
    assert rep.staged == 0 and any("survived" in p for p in rep.problems)
    assert "123-45-6789" not in " ".join(rep.problems)


# ---- the CLI and the cache --------------------------------------------------------


def test_cli_extract_needs_documents_or_all(efx, run):
    confirm_settings(efx)
    code, out, err = run(efx.ctx, "extract")
    assert code != 0 and "--all" in err


def test_cli_extract_all_prints_counts_only(efx, run, monkeypatch):
    confirm_settings(efx)
    monkeypatch.setattr(cli, "make_transcriber", lambda: _fake(efx))
    code, out, err = run(efx.ctx, "extract", "--all")
    assert code == 0, err
    assert "Staged 3 document(s)" in out
    low = (out + err).lower()
    for planted in efx.planted:
        assert planted.lower() not in low
    assert ".pdf" not in low


def test_rebuild_shows_staged_documents(efx):
    import sqlite3

    from diagnoser.rebuild import build

    extract.run_extract(efx.cfg, _fake(efx), [_doc_id(efx, "letterhead")])
    conn = sqlite3.connect(":memory:")
    build(conn, efx.data_root)
    status = dict(conn.execute("SELECT doc_id, status FROM documents").fetchall())
    assert status[_doc_id(efx, "letterhead")] == "staged"
    assert status[_doc_id(efx, "digital")] == "verified"


# ---- review fixes: numbers, ranges, reruns -----------------------------------------


@pytest.mark.parametrize(
    ("text", "num"),
    [("250,000", 250000.0), ("7,500", 7500.0), ("1,234.5", 1234.5), ("0,98", 0.98), ("5.4", 5.4), ("<0.5", 0.5)],
)
def test_thousands_and_decimal_commas(text, num):
    from diagnoser.checks import is_number, to_number

    assert to_number(text) == num and is_number(text)


def test_a_range_with_thousands_keeps_its_scale():
    from diagnoser.checks import parse_range

    assert parse_range("150,000-450,000") == (150000.0, 450000.0)
    assert parse_range("(0,74-1,35)") == (0.74, 1.35)


def test_a_platelet_count_is_recorded_at_full_scale(efx):
    labs = [{"page": 1, "analyte": "TSH", "value": "250,000", "unit": "/uL", "ref_range": "150,000-450,000"}]
    extract.run_extract(efx.cfg, _fake(efx, {"nfd": _reply(labs)}), [_doc_id(efx, "nfd")])
    row = _staged(efx, "nfd")["record"]["lab_results"][0]
    assert (row["value_num"], row["ref_low"], row["ref_high"]) == (250000.0, 150000.0, 450000.0)


def test_extract_all_skips_staged_documents_but_a_named_one_runs_again(efx):
    fake = _fake(efx)
    extract.run_extract(efx.cfg, fake, None)
    calls = len(fake.calls)
    rep = extract.run_extract(efx.cfg, _fake(efx, model="newer"), None)
    assert rep.staged == 0 and rep.skipped["already staged; name it to extract again"] == 3
    rep = extract.run_extract(efx.cfg, fake, [_doc_id(efx, "letterhead")])
    assert (rep.staged, rep.cached, len(fake.calls)) == (1, 1, calls)


def test_a_reply_off_the_contract_is_paid_for_once_and_only_a_named_rerun_sends_it_again(efx):
    from diagnoser import setup_papers

    _unverify(efx)
    nfd = sha256_file(efx.files["nfd"])
    # doc_type off the contract; the default model, so the page's candidate list sees the refusal too
    fake = _fake(efx, {**RECORDINGS, "nfd": _reply(LABS, doc_type=7)}, model=DEFAULT_MODEL)
    reps = [extract.run_extract(efx.cfg, fake, None) for _ in range(3)]
    assert sum(c.sha256 == nfd for c in fake.calls) == 1  # one paid call over three runs
    assert any("paid once" in k for k in reps[0].skipped)
    assert reps[1].skipped[extract.REJECTED_SKIP] == 1 and reps[2].skipped[extract.REJECTED_SKIP] == 1
    assert not extract.is_staged(efx.data_root, _doc_id(efx, "nfd"))
    extract.run_extract(efx.cfg, fake, None, limit=50)  # a batch skips it too
    assert sum(c.sha256 == nfd for c in fake.calls) == 1
    _, preview = setup_papers.select_extract_candidates(efx.cfg)
    assert preview.refused == 1

    rep = extract.run_extract(efx.cfg, fake, [_doc_id(efx, "nfd")])  # named: sent again
    assert sum(c.sha256 == nfd for c in fake.calls) == 2 and rep.staged == 0
    fake.replies[nfd] = RECORDINGS["nfd"]
    rep = extract.run_extract(efx.cfg, fake, [_doc_id(efx, "nfd")])
    assert rep.staged == 1 and set(_staged(efx, "nfd")["transcripts"]) == {"main"}


def test_a_refusal_under_another_model_does_not_skip(efx):
    _unverify(efx)
    nfd = sha256_file(efx.files["nfd"])
    old = _fake(efx, {**RECORDINGS, "nfd": _reply(LABS, doc_type=7)}, model="older")
    extract.run_extract(efx.cfg, old, None)
    assert extract.is_rejected(efx.data_root, _doc_id(efx, "nfd"), nfd, "older")
    assert not extract.is_rejected(efx.data_root, _doc_id(efx, "nfd"), nfd, "newer")
    new = _fake(efx, model="newer")
    rep = extract.run_extract(efx.cfg, new, None)
    assert extract.REJECTED_SKIP not in rep.skipped and sum(c.sha256 == nfd for c in new.calls) == 1
    assert extract.is_staged(efx.data_root, _doc_id(efx, "nfd"))


def test_the_page_skips_a_refused_text_file_only_when_it_would_go_to_gemini(efx):
    from diagnoser import setup_papers
    from diagnoser.contract import TEXT_PROMPT_VERSION

    (efx.cfg.raw_roots["pa1"] / "visit_notes.md").write_text("# Visit\nTSH 2.1 mIU/L\n", encoding="utf-8")
    inventory.write(efx.cfg, inventory.scan(efx.cfg).inventory)
    inv = inventory.Inventory.load_or_empty(efx.data_root / "private" / "inventory.json")
    doc_id, entry = next((d, e) for d, e in inv.entries.items() if e.path == "visit_notes.md")
    kept = {"sha256": entry.sha256, "prompt_version": TEXT_PROMPT_VERSION, "model": DEFAULT_MODEL, "reply": {}, "error": "x"}
    staging = efx.data_root / "staging" / "pa" / f"{doc_id}.json"
    staging.parent.mkdir(parents=True, exist_ok=True)
    staging.write_text(json.dumps({"transcripts": {"rejected:main": kept}}), encoding="utf-8")

    ids, _ = setup_papers.select_extract_candidates(efx.cfg, file_type="text")
    assert doc_id not in ids
    ids, _ = setup_papers.select_extract_candidates(efx.cfg, file_type="text", text_as_note=True)
    assert doc_id in ids  # staged locally as a note, with no Gemini call


def test_gemini_token_counts_go_to_the_log_per_document(efx, run, monkeypatch):
    class Counting(FakeTranscriber):
        def transcribe(self, request):
            if request.sha256 in self.replies:
                self.usage.append({"prompt": 1000, "output": 200, "thinking": 50})
            return super().transcribe(request)

    confirm_settings(efx)
    monkeypatch.setattr(cli, "make_transcriber", lambda: Counting({sha256_file(efx.files[k]): v for k, v in RECORDINGS.items()}))
    code, out, err = run(efx.ctx, "extract", "--all")
    assert code == 0, err
    assert "Gemini tokens: 3000 prompt, 600 output, 150 thinking" in out
    (log,) = efx.ctx.logs_dir.glob("extract-*.txt")
    lines = [ln for ln in log.read_text(encoding="utf-8").splitlines() if "Gemini call" in ln]
    assert len(lines) == 3
    assert all(ln.endswith(": 1 Gemini call(s), 1000 prompt, 200 output, 50 thinking token(s)") for ln in lines)


def test_a_transcript_cache_alone_is_not_staged(efx):
    import sqlite3

    from diagnoser.rebuild import build

    reply = _reply(LABS, imaging_studies=[{"page": 1, "modality": "XR", "region": "Panel 123-45-6789"}])
    extract.run_extract(efx.cfg, _fake(efx, {"nfd": reply}), [_doc_id(efx, "nfd")])  # refused after caching
    assert not extract.is_staged(efx.data_root, _doc_id(efx, "nfd"))
    conn = sqlite3.connect(":memory:")
    build(conn, efx.data_root)
    (status,) = conn.execute("SELECT status FROM documents WHERE doc_id = ?", (_doc_id(efx, "nfd"),)).fetchone()
    assert status == "inventoried"


def test_a_failure_in_one_document_skips_only_that_one(efx):
    class Flaky(FakeTranscriber):
        def transcribe(self, request):
            if request.sha256 == sha256_file(efx.files["nfd"]):
                raise ConnectionError("network")
            return super().transcribe(request)

    fake = Flaky({sha256_file(efx.files[k]): v for k, v in RECORDINGS.items()})
    rep = extract.run_extract(efx.cfg, fake)
    assert rep.staged == 2 and rep.skipped["failed (ConnectionError); run it again by doc_id"] == 1


def test_spaced_ranges_and_digits_in_names():
    from diagnoser.ocr import Word

    def row(*texts, y=0):
        return [Word(t, 1.0, (10.0 * i, y, 10.0 * i + 8, y + 10)) for i, t in enumerate(texts)]

    words = {1: row("Vitamin", "B12", "410", "pg/mL", "200", "-", "900") + row("Hemoglobin", "A1c", "5.4", y=40)}
    labs = [
        {"page": 1, "analyte": "Vitamin B12", "value": "900"},  # the upper bound, spaced: caught
        {"page": 1, "analyte": "Hemoglobin A1c", "value": "1"},  # the 1 in A1c isn't a result
        {"page": 1, "analyte": "Vitamin B12", "value": "410"},
    ]
    assert check_lab_rows(labs, words) == [
        Check("lab_results", 0, 1, "value_is_ref_bound"),
        Check("lab_results", 1, 1, "value_not_on_row"),
    ]


def test_flags_are_only_compared_where_the_range_reads():
    from diagnoser.checks import range_flag

    rows = [
        {"page": 1, "value": "14.0", "ref_range": "M: 13.5-17.5", "flag": "H"},
        {"page": 1, "value": "positive", "ref_range": "<5", "flag": "H"},
        {"page": 1, "value": "<=3.5", "ref_range": "3.5-5.0"},
    ]
    assert check_flags(rows) == []
    assert range_flag("<3.0", 3.5, 5.0) == "L" and range_flag("<0.5", 0.4, 5.0) is None
    assert range_flag(">60", None, 50) == "H" and range_flag(">40", None, 50) is None


def test_a_unit_stuck_to_the_value_still_counts_and_odd_commas_read_whole():
    from diagnoser.checks import to_number
    from diagnoser.ocr import Word

    words = {1: [Word(t, 1.0, (10.0 * i, 0, 10.0 * i + 8, 10)) for i, t in enumerate(["LDL", "112mg/dL", "(<100)"])]}
    assert check_lab_rows([{"page": 1, "analyte": "LDL", "value": "112"}], words) == []
    assert to_number("12,3456") == 12.3456


@pytest.mark.parametrize(
    ("text", "bounds"),
    [
        ("<.50", (None, 0.5)),
        ("(.50-1.20)", (0.5, 1.2)),
        (".5-.9", (0.5, 0.9)),
        ("65-99 mg/dL", (65.0, 99.0)),
        ("65 - 99 mg/dL", (65.0, 99.0)),
        ("0.0-0.4%", (0.0, 0.4)),
        ("3.5-5.3 mmol/L", (3.5, 5.3)),
        ("80-100 fL", (80.0, 100.0)),
        ("3.8-10.8 x10^3/uL", (3.8, 10.8)),
        ("3.8-10.8 10*3/µL", (3.8, 10.8)),
        ("150,000-450,000 /uL", (150000.0, 450000.0)),
        ("> OR = 60 mL/min/1.73m2", (60.0, None)),
        ("3.8-10.8 x 10^3/uL", (3.8, 10.8)),
        ("(65-99) mg / dL", (65.0, 99.0)),
        ("30-100 mIU/mL", (30.0, 100.0)),
        ("4.5-5.9 M/uL", (4.5, 5.9)),
        ("0-5 /HPF", (0.0, 5.0)),
        ("60-120 mL/min/1.73m2", (60.0, 120.0)),
        ("60-120 mL/min/1.73m².", (60.0, 120.0)),
        ("<150 mg/dL", (None, 150.0)),
        ("<150 10^3/uL", (None, 150.0)),
        ("<150 x10E3/uL", (None, 150.0)),
        ("< or equal to 5.0 mg/dL", (None, 5.0)),
        ("≤.50", (None, 0.5)),
        ("<1,500 ng/mL", (None, 1500.0)),
        ("150 000-450 000", (150000.0, 450000.0)),
        ("4 500 - 10 500 /uL", (4500.0, 10500.0)),
        ("<150 000", (None, 150000.0)),
        ("</=150", (None, 150.0)),
        ("< OR = 150", (None, 150.0)),
        (">= 60", (60.0, None)),
        ("(<150) mg/dL", (None, 150.0)),
        ("<30 mg/g creat", (None, 30.0)),
        ("<5.7 % of total Hgb", (None, 5.7)),
        ("<20 Units", (None, 20.0)),
        ("<0.90 index", (None, 0.9)),
        ("<120 mm Hg", (None, 120.0)),
        (">59 mL/min/1.73", (59.0, None)),
        (">=60 mL/min/1.73 sq m", (60.0, None)),
        ("<100 mg/dL (calc)", (None, 100.0)),
        ("<5.0 (calc)", (None, 5.0)),
        ("<500 ng/mL FEU", (None, 500.0)),
        ("<1.0 AI", (None, 1.0)),
        ("<20 units/mL", (None, 20.0)),
        ("<20 U", (None, 20.0)),
        ("<30 mcg/mg Cr", (None, 30.0)),
        ("<150 mg/24 hrs", (None, 150.0)),
        ("<1.30 log copies/mL", (None, 1.3)),
        ("<5 WBC/hpf", (None, 5.0)),
        ("<15 GPL", (None, 15.0)),
        ("<1.0 S/CO", (None, 1.0)),
        ("<0.10 kUA/L", (None, 0.1)),
        ("0,125-0,250", (0.125, 0.25)),
    ],
)
def test_ranges_with_units_and_leading_points_keep_their_scale(text, bounds):
    from diagnoser.checks import parse_range

    assert parse_range(text) == bounds


@pytest.mark.parametrize(
    "text",
    [
        # a number after the bound may be a flattened 10^3 or a condition: never glued on to the bound
        "150-450 103/uL", "150-450 10 3/uL", "4.2-5.8 106/uL", "150-450 1,000/uL", "70-140 2 hr/pp", "60-100 18/yr",
        "0.4-4.0 1st/trimester", "4.0 - 5.6 10 %", "<450 103/uL", "<0.5 10-3/uL", "<140 2 hr/pp",
        "<10 3", "<450 103", "150-450 103", "4.0-5.6 10", "<10^3", "<10*3/uL", "<1:40", "> 1:80",
        # words that may make the range conditional
        "65-99 mg/dL fasting", "13.5-17.5 M", "M 13.5-17.5 F 12.0-15.5", "13.5-17.5 male/adult", "65-99 fasting/adult",
        "10-20 week/gestation", "10-20 trough/peak", "13.5-17.5 M/F", "13.5-17.5 M/12.0", "120-130/80", "65-99/100",
        "<30 ng/mL deficient", "<100 fasting", "<150 mg/dL (desirable)", "<5 yrs 10", "<", "< negative", "100 200-300", "450-150", "0,500-1,000", "0,5-1,000",
        "<" + " " * 20000,
        "negative", "", None,
    ],
)
def test_a_range_that_may_not_mean_what_it_says_is_not_read(text):
    from diagnoser.checks import parse_range

    assert parse_range(text) == (None, None)


def test_a_value_with_a_leading_point_is_a_number():
    from diagnoser.checks import is_number, to_number

    assert is_number(".62") and to_number(".62") == 0.62 and to_number("<.50") == 0.5
    assert not is_number(".") and not is_number("1.2.3")


def test_a_leading_point_on_the_page_keeps_its_scale():
    words = {1: _row("Creatinine", ".62", "mg/dL", "(.50-1.20)") + _row("Troponin", ".04", "0.0-.9", y=40)}
    labs = [
        {"page": 1, "analyte": "Creatinine", "value": ".62"},
        {"page": 1, "analyte": "Creatinine", "value": "0.62"},
        {"page": 1, "analyte": "Creatinine", "value": "62"},  # the point lost: a hundredfold misread
        {"page": 1, "analyte": "Creatinine", "value": "1.20"},
        {"page": 1, "analyte": "Troponin", "value": "0.9"},
    ]
    assert check_lab_rows(labs, words) == [
        Check("lab_results", 2, 1, "value_not_on_row"),
        Check("lab_results", 3, 1, "value_is_ref_bound"),
        Check("lab_results", 4, 1, "value_is_ref_bound"),
    ]


def test_dot_leaders_are_not_a_decimal_point():
    words = {1: _row("TSH", "....2.1") + _row("AST", ".31.5", y=40)}
    assert check_lab_rows([{"page": 1, "analyte": "TSH", "value": "2.1"}, {"page": 1, "analyte": "AST", "value": "31.5"}], words) == []


def test_a_flag_on_a_strict_bound_agrees():
    def check(value, ref_range, flag=None):
        return [c.kind for c in check_flags([{"page": 1, "value": value, "ref_range": ref_range, "flag": flag}])]

    for strict in ("<150", "(<150)", "< 150 mg/dL", "<150 10^3/uL"):
        assert check("150", strict, "H") == [], strict
    assert check("60", ">60", "L") == []
    assert check("150", "<150", "L") == ["flag_disagrees"]
    assert check("149", "<150", "H") == ["flag_disagrees"]
    for inclusive in ("<=150", "</=150", "≤150", "< OR = 150", "< or equal to 150", "100-150"):
        assert check("150", inclusive, "H") == ["flag_disagrees"], inclusive
    assert check("<150", "<150", "H") == ["flag_disagrees"]  # below the bound, not on it
    assert check("104", "65-99 mg/dL") == ["out_of_range"]


def _row(*texts, y=0):
    from diagnoser.ocr import Word

    return [Word(t, 1.0, (10.0 * i, y, 10.0 * i + 8, y + 10)) for i, t in enumerate(texts)]


@pytest.mark.parametrize("a1c_first", [True, False])
def test_a_name_inside_a_longer_name_finds_its_own_row(a1c_first):
    words = {1: _row("Hemoglobin", "A1c", "5.4", "%", "(4.0-5.6)", y=0 if a1c_first else 40)
             + _row("Hemoglobin", "14.1", "g/dL", "(13.5-17.5)", y=40 if a1c_first else 0)}

    def kinds(analyte, value):
        return [c.kind for c in check_lab_rows([{"page": 1, "analyte": analyte, "value": value}], words)]

    assert kinds("Hemoglobin", "14.1") == [] and kinds("Hemoglobin A1c", "5.4") == []
    assert kinds("Hemoglobin", "5.4") == ["value_from_other_row"]
    assert kinds("Hemoglobin", "13.5") == ["value_is_ref_bound"]


@pytest.mark.parametrize("other", [("TSH",), ("TSH", "panel"), ("TSH", "-"), ("TSH", "0.4-4.0")])
def test_a_row_with_the_name_and_no_result_is_not_its_row(other):
    result = ("TSH", "serum", "final", "2.1", "mIU/L")
    for first, second in ((other, result), (result, other)):
        words = {1: _row(*first) + _row(*second, y=40)}
        assert check_lab_rows([{"page": 1, "analyte": "TSH", "value": "2.1"}], words) == []


def test_a_number_in_the_name_is_not_taken_for_the_result():
    words = {1: _row("CA", "125", "ratio", "3") + _row("CA", "125", "12", y=40)}
    assert check_lab_rows([{"page": 1, "analyte": "CA 125", "value": "12"}], words) == []


def test_separate_bound_columns_and_non_digit_results_in_pdf_check():
    words = {1: _row("TSH", "4.0", "0.4", "4.0") + _row("Ferritin", "4.0", "0.4", y=40) + _row("Urine", "protein", "Negative", y=80)}
    # TSH prints 4.0 twice (result and high-bound column) -> ok
    assert check_lab_rows([{"page": 1, "analyte": "TSH", "value": "4.0", "ref_range": "0.4-4.0"}], words) == []
    # Ferritin prints 4.0 only once, matching ref_range bound -> value_is_ref_bound
    assert check_lab_rows([{"page": 1, "analyte": "Ferritin", "value": "4.0", "ref_range": "0.4-4.0"}], words) == [
        Check("lab_results", 0, 1, "value_is_ref_bound")
    ]
    # Non-digit result "Negative" on the row passes; missing "Positive" flags value_not_on_row
    assert check_lab_rows([{"page": 1, "analyte": "Urine protein", "value": "Negative"}], words) == []
    assert check_lab_rows([{"page": 1, "analyte": "Urine protein", "value": "Positive"}], words) == [
        Check("lab_results", 0, 1, "value_not_on_row")
    ]


def test_a_failure_traceback_goes_to_the_error_hook(efx):
    class Broken(FakeTranscriber):
        def transcribe(self, request):
            raise KeyError("x")

    seen = []
    rep = extract.run_extract(efx.cfg, Broken({}), [_doc_id(efx, "nfd")], on_error=lambda exc: seen.append(exc) or "error-1.log")
    assert isinstance(seen[0], KeyError)
    assert list(rep.skipped) == ["failed (KeyError, traceback in error-1.log); run it again by doc_id"]


def test_hemoglobin_whole_blood_beside_a1c_and_unit_mismatched_range():
    from diagnoser.checks import check_flags, check_lab_rows

    words = {1: _row("Hemoglobin,", "Whole", "Blood", "14.1", "g/dL", "(13.5-17.5)", y=0)
             + _row("Hemoglobin", "A1c", "5.4", "%", "(4.0-5.6)", y=40)}
    labs = [{"analyte": "Hemoglobin", "value": "14.1", "page": 1}, {"analyte": "Hemoglobin A1c", "value": "5.4", "page": 1}]
    assert check_lab_rows(labs, words) == []
    # The bounds are in another scale, so no flag is compared; the highlight says why (#92, ING-16).
    assert [c.kind for c in check_flags([{"page": 1, "value": "5.0", "unit": "mmol/L", "ref_range": "70-100 mg/dL", "flag": None}])] == [
        "unit_differs_from_range"
    ]


# ---- the same-row check: the first result after the name, a split comparator, a negated phrase ----


def _kinds(labs, words):
    return sorted((c.index, c.kind) for c in check_lab_rows(labs, words) + check_flags(labs))


def test_an_earlier_result_on_a_cumulative_row_is_not_the_result():
    words = {1: _row("Glucose", "91", "104", "mg/dL", "70-99")}
    lab = {"page": 1, "analyte": "Glucose", "unit": "mg/dL", "ref_range": "70-99"}
    assert _kinds([lab | {"value": "91"}], words) == []
    assert _kinds([lab | {"value": "104", "flag": "H"}], words) == [(0, "value_not_first_on_row")]
    assert _kinds([lab | {"value": "88"}], {1: _row("Glucose", "91", "88", "mg/dL", "70-99")}) == [(0, "value_not_first_on_row")]


def test_a_cumulative_table_read_one_row_per_column_highlights_only_what_matches_nothing():
    words = {1: _row("Glucose", "91", "104", "88", "mg/dL", "70-99")}
    lab = {"page": 1, "analyte": "Glucose", "unit": "mg/dL", "ref_range": "70-99"}
    # The newest column holds the first result, so the older ones on its row raise nothing...
    assert _kinds([lab | {"value": "91"}, lab | {"value": "104", "flag": "H"}, lab | {"value": "88"}], words) == []
    # ...in whatever order they come.
    assert _kinds([lab | {"value": "88"}, lab | {"value": "91"}], words) == []
    # Without the first result among them, each older column is still highlighted.
    assert _kinds([lab | {"value": "104", "flag": "H"}, lab | {"value": "88"}], words) == [
        (0, "value_not_first_on_row"), (1, "value_not_first_on_row")]
    # A value on no column of the row keeps its own check.
    assert _kinds([lab | {"value": "91"}, lab | {"value": "77"}], words) == [(1, "value_not_on_row")]


def test_multi_date_values_equal_to_reference_bounds_are_not_false_alarms():
    # Multi-date row where older draws equal the low and high bounds of the printed range.
    words = {1: _row("Glucose", "91", "99", "70", "mg/dL", "70-99")}
    lab = {"page": 1, "analyte": "Glucose", "unit": "mg/dL", "ref_range": "70-99"}
    assert _kinds([lab | {"value": "91"}, lab | {"value": "99"}, lab | {"value": "70"}], words) == []
    # Missing the first result (91), reading only 99 is value_not_first_on_row, not value_is_ref_bound.
    assert _kinds([lab | {"value": "99"}], words) == [(0, "value_not_first_on_row")]

    # Multi-date row with separate Low / High columns.
    words = {1: _row("TSH", "1.5", "4.0", "0.4", "4.0")}
    tsh = {"page": 1, "analyte": "TSH", "ref_range": "0.4-4.0"}
    assert _kinds([tsh | {"value": "1.5"}, tsh | {"value": "4.0"}], words) == []

    # Single-date and multi-date one-sided comparator range (<100).
    ldl = {"page": 1, "analyte": "LDL", "ref_range": "<100"}
    assert _kinds([ldl | {"value": "100"}], {1: _row("LDL", "100", "<100")}) == []
    assert _kinds([ldl | {"value": "112", "flag": "H"}, ldl | {"value": "100"}], {1: _row("LDL", "112", "100", "<100")}) == []
    # Genuine misread of the comparator bound when 100 isn't also a result column.
    assert _kinds([ldl | {"value": "100"}], {1: _row("LDL", "112", "<100")}) == [(0, "value_is_ref_bound")]

    # Multi-date row whose reference range comes from a footnote (not printed on the row).
    words = {1: _row("Glucose", "95", "99", "88")}
    assert _kinds([lab | {"value": "95"}, lab | {"value": "99"}, lab | {"value": "88"}], words) == []

    # Single-date genuine misread of a printed range bound is still caught.
    assert _kinds([lab | {"value": "99"}], {1: _row("Glucose", "91", "mg/dL", "70-99")}) == [(0, "value_is_ref_bound")]


def test_the_neighbouring_test_on_a_two_column_line_keeps_its_highlight():
    words = {1: _row("AST", "31", "U/L", "10-40", "ALT", "35", "U/L", "7-56")}
    labs = [{"page": 1, "analyte": "AST", "value": "31"}, {"page": 1, "analyte": "ALT", "value": "31"}]
    assert _kinds(labs, words) == [(1, "value_not_first_on_row")]


def test_two_tests_swapped_on_one_printed_line_are_caught():
    words = {1: _row("AST", "31", "U/L", "10-40", "ALT", "35", "U/L", "7-56")}
    right = [{"page": 1, "analyte": "AST", "value": "31"}, {"page": 1, "analyte": "ALT", "value": "35"}]
    swapped = [{"page": 1, "analyte": "AST", "value": "35"}, {"page": 1, "analyte": "ALT", "value": "31"}]
    assert check_lab_rows(right, words) == []
    assert _kinds(swapped, words) == [(0, "value_not_first_on_row"), (1, "value_not_first_on_row")]


def test_a_later_result_on_the_row_is_a_highlight_not_a_second_pass():
    assert "value_not_first_on_row" not in extract.DOUBT


@pytest.mark.parametrize("sign", ["<", "<=", "≤"])
def test_a_comparator_printed_apart_belongs_to_its_number(sign):
    words = {1: _row("CRP", sign, "0.5", "mg/L", "0.0-1.0")}
    lab = {"page": 1, "analyte": "CRP", "ref_range": "0.0-1.0"}
    kept = "<=0.5" if sign != "<" else "<0.5"
    assert check_lab_rows([lab | {"value": kept}], words) == []
    assert check_lab_rows([lab | {"value": "0.5"}], words) == [Check("lab_results", 0, 1, "value_not_on_row")]


@pytest.mark.parametrize(
    ("printed", "read"),
    [(("Not", "Detected"), "Detected"), (("Non", "Reactive"), "Reactive"), (("None", "Seen"), "Seen"),
     (("Non-", "Reactive"), "Reactive"), (("Negative", "for", "Growth"), "Growth"), (("No", "Growth"), "Growth")],
)
def test_a_qualitative_result_read_without_its_negator_is_caught(printed, read):
    words = {1: _row("Zindle", "Ab", *printed, "Final")}
    assert check_lab_rows([{"page": 1, "analyte": "Zindle Ab", "value": " ".join(printed)}], words) == []
    assert check_lab_rows([{"page": 1, "analyte": "Zindle Ab", "value": read}], words) == [Check("lab_results", 0, 1, "value_not_on_row")]


def test_a_result_after_a_status_word_and_a_repeated_phrase_still_pass():
    words = {1: _row("Zindle", "PCR", "Final", "Detected", "Not", "Detected")}
    assert check_lab_rows([{"page": 1, "analyte": "Zindle PCR", "value": "Detected"}], words) == []


def test_a_text_result_is_looked_for_after_its_name_only():
    words = {1: _row("Leukocytes", "Not", "Detected", "Nitrite", "Detected")}
    right = [{"page": 1, "analyte": "Leukocytes", "value": "Not Detected"}, {"page": 1, "analyte": "Nitrite", "value": "Detected"}]
    assert check_lab_rows(right, words) == []
    # Nitrite read as the neighbour's "Not Detected", which is printed before its name on the line: caught.
    assert check_lab_rows([{"page": 1, "analyte": "Nitrite", "value": "Not Detected"}], words) == [
        Check("lab_results", 0, 1, "value_not_on_row")
    ]


def test_a_text_result_is_not_taken_from_the_next_tests_name_on():
    words = {1: _row("Leukocytes", "Not", "Detected", "Nitrite", "Detected")}
    nitrite = {"page": 1, "analyte": "Nitrite", "value": "Detected"}
    assert check_lab_rows([{"page": 1, "analyte": "Leukocytes", "value": "Detected"}, nitrite], words) == [
        Check("lab_results", 0, 1, "value_not_on_row")
    ]
    # A value that holds another row's name is still found.
    words = {1: _row("Culture", "Zindle", "Growth")}
    labs = [{"page": 1, "analyte": "Culture", "value": "Zindle Growth"}, {"page": 1, "analyte": "Zindle", "value": "Growth"}]
    assert check_lab_rows(labs, words) == []


def test_a_date_after_the_name_is_not_the_first_result():
    words = {1: _row("Glucose", "12/01/2026", "91", "mg/dL", "70-99") + _row("TSH", "08:10", "2.1", y=40)}
    labs = [{"page": 1, "analyte": "Glucose", "value": "91"}, {"page": 1, "analyte": "TSH", "value": "2.1"}]
    assert check_lab_rows(labs, words) == []
    # A bare 1- or 2-digit number is still a result: a 2-digit glucose is first, so a later value isn't.
    words = {1: _row("Glucose", "65", "91", "mg/dL", "70-99")}
    assert check_lab_rows([{"page": 1, "analyte": "Glucose", "value": "91"}], words) == [
        Check("lab_results", 0, 1, "value_not_first_on_row")
    ]


# ---- the unit: the transcribed one must be printed on the test's row ----


def test_a_misread_unit_is_caught_even_when_it_silences_the_flag_check():
    # ING-16: mg/L printed, mg/dL transcribed would store the value 10x off.
    words = {1: _row("CRP", "1.2", "mg/L", "0.0-3.0")}
    lab = {"page": 1, "analyte": "CRP", "value": "1.2", "ref_range": "0.0-3.0"}
    assert _kinds([lab | {"unit": "mg/L"}], words) == []
    assert _kinds([lab | {"unit": "mg/dL"}], words) == [(0, "unit_not_on_row")]
    # With the unit printed in the range, the mismatch also says why no flag is compared.
    words = {1: _row("CRP", "12", "(0.0-3.0", "mg/L)")}
    lab = {"page": 1, "analyte": "CRP", "value": "12", "ref_range": "0.0-3.0 mg/L"}
    assert _kinds([lab | {"unit": "mg/L"}], words) == [(0, "out_of_range")]
    assert _kinds([lab | {"unit": "mg/dL"}], words) == [(0, "unit_differs_from_range"), (0, "unit_not_on_row")]


@pytest.mark.parametrize(
    ("printed", "read"),
    [
        (("mg/dL",), "MG/DL"),
        (("uIU/mL",), "µIU/mL"),
        (("μIU/mL",), "uIU/mL"),
        (("mcg/dL",), "ug/dL"),
        (("mm", "Hg"), "mmHg"),
        (("mmHg",), "mm Hg"),
        (("x10^3", "/uL"), "x10^3/uL"),
        (("K/uL",), "10^3/uL"),
        (("x10E3/uL",), "10*3/uL"),
        (("IU/L",), "U/L"),
        (("Units/L",), "U/L"),
        (("mL/min/1.73", "m2"), "mL/min/1.73m2"),
        (("(mg/dL)",), "mg/dL"),
        (("mg/dL", "(calc)"), "mg/dL (calc)"),
        (("seconds",), "sec"),
        (("103/uL",), "10^3/uL"),  # a superscript flattened into the word
        (("10", "3/uL"), "10^3/uL"),  # ... or split from it
        (("x10", "3/uL"), "x10^3/uL"),
    ],
)
def test_a_unit_matches_whatever_its_case_spacing_or_spelling(printed, read):
    words = {1: _row("Zindle", "5.0", *printed, "1.0-9.0")}
    assert check_lab_rows([{"page": 1, "analyte": "Zindle", "value": "5.0", "unit": read}], words) == []


@pytest.mark.parametrize(
    ("printed", "read"),
    [("mg/L", "mg/dL"), ("mg/dL", "g/dL"), ("g/dL", "g/L"), ("mmol/L", "mg/dL"), ("ng/mL", "pg/mL"), ("%", "mg/dL")],
)
def test_a_unit_the_row_does_not_print_is_caught(printed, read):
    words = {1: _row("Zindle", "5.0", printed, "1.0-9.0")}
    assert check_lab_rows([{"page": 1, "analyte": "Zindle", "value": "5.0", "unit": read}], words) == [
        Check("lab_results", 0, 1, "unit_not_on_row")
    ]


@pytest.mark.parametrize("printed", ["U", "Units"])
@pytest.mark.parametrize("read", ["U/L", "IU/L", "U/mL", "Units/L"])
def test_a_bare_u_on_the_row_stands_for_any_unit_counted_in_u(printed, read):
    words = {1: _row("Zindle", "31", printed, "10-40")}
    assert check_lab_rows([{"page": 1, "analyte": "Zindle", "value": "31", "unit": read}], words) == []
    assert check_lab_rows([{"page": 1, "analyte": "Zindle", "value": "31", "unit": "mg/dL"}], words) == [
        Check("lab_results", 0, 1, "unit_not_on_row")
    ]


def test_a_unit_stuck_to_the_value_or_the_range_counts():
    lab = {"page": 1, "analyte": "Zindle", "value": "5.4"}
    assert check_lab_rows([lab | {"unit": "%"}], {1: _row("Zindle", "5.4%", "4.0-5.6")}) == []
    assert check_lab_rows([lab | {"unit": "mg/L"}], {1: _row("Zindle", "5.4", "1.0-9.0mg/L")}) == []
    assert check_lab_rows([lab | {"unit": "mg/dL"}], {1: _row("Zindle", "5.4mg/L", "1.0-9.0")}) == [
        Check("lab_results", 0, 1, "unit_not_on_row")
    ]


def test_a_row_that_prints_no_unit_raises_nothing():
    # A cumulative table with its unit in the header, or a ratio: nothing on the row to compare with.
    words = {1: _row("Zindle", "5.0", "4.8", "1.0-9.0", "H")}
    assert check_lab_rows([{"page": 1, "analyte": "Zindle", "value": "5.0", "unit": "mg/dL"}], words) == []
    # A unit-like word in the test's own name isn't the row's unit.
    words = {1: _row("Zindle/Creatinine", "Ratio", "15", "6-22")}
    assert check_lab_rows([{"page": 1, "analyte": "Zindle/Creatinine Ratio", "value": "15", "unit": "mg/dL"}], words) == []
    # None printed and none read.
    assert check_lab_rows([{"page": 1, "analyte": "Zindle", "value": "5.0", "unit": None}], {1: _row("Zindle", "5.0", "1.0-9.0", "H")}) == []


@pytest.mark.parametrize(
    "printed",
    [
        ("5.0", "mg/L", "1.0-9.0"),
        ("5.0", "1.0-9.0", "mg/L"),
        ("5.0", "H", "(1.0", "-", "4.0", "mg/L)"),
        ("mg/L", "5.0", "1.0-9.0"),
        ("5.0mg/L",),
        ("5.0", "x10^3", "/uL"),
        ("5.0", "10", "3/uL"),
        ("12/01/2026", "5.0", "%"),
        (",", "Serum", "5.0", "mIU/L"),
    ],
)
def test_a_printed_unit_that_was_not_read_is_marked(printed):
    for unit in (None, "", " "):
        assert _kinds([{"page": 1, "analyte": "Zindle", "value": "5.0", "unit": unit}], {1: _row("Zindle", *printed)}) == [(0, "unit_left_out")]


@pytest.mark.parametrize("printed", ["5.0 K/mcL", "5.0 cells/mcL", "5.0 mm Hg", "5.0 M 1-9 g/dL", "5.0 Final mg/dL", "5.0 Ref: 1-9 mg/dL",
                                     "5.0 H* mg/dL", "5.0 x 10^3/uL"])
def test_a_unit_printed_another_common_way_is_marked_too(printed):
    words = {1: _row("Zindle", *printed.split())}
    assert _kinds([{"page": 1, "analyte": "Zindle", "value": "5.0", "unit": None}], words) == [(0, "unit_left_out")]


def test_mcl_and_ul_are_one_unit():
    for printed, read in (("K/mcL", "K/uL"), ("K/uL", "K/mcL"), ("K/mcL", "K/mcL")):
        assert _kinds([{"page": 1, "analyte": "Zindle", "value": "5.0", "unit": read}], {1: _row("Zindle", "5.0", printed)}) == [], printed


@pytest.mark.parametrize(
    "printed",
    [
        ("5.0", "ratio", "1.0-9.0"),
        ("5.0", "index"),
        ("5.0", "4.8", "1.0-9.0"),
        ("5.0", "17-OHP", "50", "ng/dL"),
        ("5.0", "ALT", "35", "U/L"),  # the next test on the line, though it wasn't read
        ("5.0", "1.0-9.0", "Quorn", "%", "20", "%"),
    ],
)
def test_a_missing_unit_stays_quiet_when_none_is_printed_for_that_test(printed):
    assert _kinds([{"page": 1, "analyte": "Zindle", "value": "5.0", "unit": None}], {1: _row("Zindle", *printed)}) == []


def test_another_tests_unit_does_not_mark_a_result_without_one():
    # "% Quorn" starts with what looks like a unit, so only its name, which was read, says that it isn't Zindle's.
    words = {1: _row("Zindle", "5.0", "%", "Quorn", "20", "%")}
    labs = [{"page": 1, "analyte": "Zindle", "value": "5.0", "unit": None}, {"page": 1, "analyte": "% Quorn", "value": "20", "unit": "%"}]
    assert _kinds(labs, words) == []
    # A result in words has no use for a unit.
    assert _kinds([{"page": 1, "analyte": "Zindle", "value": "Negative", "unit": None}], {1: _row("Zindle", "Negative", "mg/dL")}) == []


def test_another_tests_unit_on_a_two_column_line_is_on_the_row():
    words = {1: _row("AST", "31", "U/L", "10-40", "ALT", "35", "U/L", "7-56")}
    labs = [{"page": 1, "analyte": "AST", "value": "31", "unit": "U/L"}, {"page": 1, "analyte": "ALT", "value": "35", "unit": "U/L"}]
    assert check_lab_rows(labs, words) == []


def test_a_range_in_a_synonym_of_the_unit_is_still_compared():
    # x10^3/uL and K/uL convert alike in the unit table, so the bounds are in the value's scale.
    lab = {"page": 1, "value": "12.0", "unit": "K/uL", "ref_range": "4.0-11.0 x10^3/uL", "flag": None}
    assert [c.kind for c in check_flags([lab])] == ["out_of_range"]


def test_a_unit_check_is_a_highlight_not_a_second_pass():
    assert not {"unit_not_on_row", "unit_left_out", "unit_differs_from_range"} & extract.DOUBT


# ---- Gemini's failures stop the run: a rejected key, a used-up quota, or three errors in a row ----


GEMINI_DOCS = ("digital", "nfd", "spouse", "letterhead")


def _api_error(code: int, status: str):
    from google.genai import errors

    cls = errors.ServerError if code >= 500 else errors.ClientError
    return cls(code, {"error": {"code": code, "message": "synthetic", "status": status}})


class _Models:
    """A Gemini client's `models` that raises each outcome in turn (the last repeats); a dict is a good reply."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def generate_content(self, **kwargs):
        from types import SimpleNamespace

        self.calls += 1
        out = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(out, BaseException):
            raise out
        return SimpleNamespace(text=json.dumps(out))


def _gemini(models):
    from types import SimpleNamespace

    from diagnoser.transcribe import GeminiTranscriber

    return GeminiTranscriber(model="gemini-test", client=SimpleNamespace(models=models), sleep=lambda s: None)


@pytest.mark.parametrize(("code", "status", "said"), [(401, "UNAUTHENTICATED", "key rejected"), (429, "RESOURCE_EXHAUSTED", "quota reached")])
def test_a_rejected_key_or_quota_stops_the_run_and_leaves_the_rest_waiting(efx, code, status, said):
    _unverify(efx)
    models = _Models(_api_error(code, status))
    logs = []
    rep = extract.run_extract(efx.cfg, _gemini(models), [_doc_id(efx, k) for k in GEMINI_DOCS], on_error=lambda e: logs.append(e) or "error-1.log")
    assert models.calls == 1  # no second document is read or sent
    assert rep.stopped.startswith(f"Stopped: {said}") and f"HTTP {code}" in rep.stopped
    assert rep.left == len(GEMINI_DOCS) and rep.skipped == {} and rep.staged == 0
    assert not list((efx.data_root / "staging").glob("*/*.json"))  # nothing is marked failed
    assert len(logs) == 1 and getattr(logs[0], "code", None) == code  # Gemini's own answer, logged once
    assert extract.summary(rep)[-1] == f"{rep.stopped} {len(GEMINI_DOCS)} document(s) left waiting for the next run."


def test_gemini_unavailable_is_retried_then_three_in_a_row_stop_the_run(efx):
    _unverify(efx)
    models = _Models(_api_error(503, "UNAVAILABLE"))
    logs = []
    rep = extract.run_extract(efx.cfg, _gemini(models), [_doc_id(efx, k) for k in GEMINI_DOCS], on_error=lambda e: logs.append(e) or "error-1.log")
    assert models.calls == 3 * 3  # three documents, three attempts each
    assert rep.skipped == {"Gemini unavailable, try later (HTTP 503, 3 tries)": 3}  # grouped, no log names
    assert rep.stopped == "Stopped: Gemini unavailable, try later (3 Gemini errors in a row)." and rep.left == 1
    assert len(logs) == 1


def test_a_document_that_works_resets_the_count_of_errors_in_a_row(efx):
    _unverify(efx)
    unavailable = [_api_error(503, "UNAVAILABLE")] * 3
    models = _Models(*unavailable, *unavailable, RECORDINGS["spouse"], *unavailable, _api_error(503, "UNAVAILABLE"))
    rep = extract.run_extract(efx.cfg, _gemini(models), [_doc_id(efx, k) for k in GEMINI_DOCS])
    assert rep.staged == 1 and sum(rep.skipped.values()) == 3 and not rep.stopped


def test_the_page_says_first_what_was_not_read_and_the_one_way_to_go_on(efx):
    """A run that stopped early reads as unfinished: how many papers were read, why the rest weren't, and one place to go."""
    from diagnoser import setup_papers, setup_reading
    from diagnoser.serve.page_base import ServeState

    _unverify(efx)
    state = ServeState(ctx=efx.ctx, port=54329, mode="real")
    cfg = efx.ctx.load()
    # The PDF filter, so the page names only documents ready to send. With "all", every inventory entry runs in
    # doc_id order, and a doc_id is a file hash: the fixtures' PDFs and zips differ from one session to the next
    # (their creation times), so whether an unreadable or unassigned file sorts before the first PDF, and is
    # skipped before the stop, changes with the session.
    ready, _ = setup_papers.select_extract_candidates(cfg, file_type="pdf")
    assert len(ready) >= extract.GEMINI_ERRORS_IN_A_ROW

    def stopped(*answers):
        with pytest.raises(setup_reading.NotAllRead) as got:
            setup_reading.run_extract_action(state, cfg, _gemini(_Models(*answers)), file_type="pdf")
        said = str(got.value)
        assert "uv run" not in said and "HTTP" not in said and "Gemini" not in said and "nothing is lost" in said.lower()
        return said, got.value

    none = f"None of the {len(ready)} papers were read. "
    refused = "The AI reader key saved on this computer was refused"
    for answer in (_api_error(401, "UNAUTHENTICATED"), _api_error(400, "API key not valid. Please pass a valid API key.")):
        said, stop = stopped(answer)
        assert said.startswith(none + refused) and (stop.read, stop.total, stop.fix.href) == (0, len(ready), "/setup#gemini-key")
    said, stop = stopped(_api_error(429, "RESOURCE_EXHAUSTED"))
    assert said.startswith(none + "The AI reader has reached its limit for now. Wait a few minutes, then try again. "
                           "If it says the same, try again tomorrow.") and stop.fix.href == "/setup/run/extract"
    said, stop = stopped(_api_error(503, "UNAVAILABLE"))
    assert said.startswith(none + "The AI reader is too busy or isn't answering just now") and "charged" not in said  # it said no at once
    for answer in (_api_error(504, "DEADLINE_EXCEEDED"), httpx.ReadTimeout("synthetic")):
        said, stop = stopped(answer)
        assert said.startswith(none + "The AI reader is too busy or isn't answering just now. Wait a while, then try again. "
                               "A paper that was being read may be charged again. ")
    for answer in (httpx.ConnectError("synthetic"), httpx.ReadError("synthetic"), httpx.RemoteProtocolError("synthetic")):
        said, stop = stopped(answer)
        assert said.startswith(none + "This computer couldn't reach the AI reader over the internet, or the connection broke off. Check that the internet works, "
                               "then try again. A paper that was being read may be charged again. ")
    said, stop = stopped({"not": "the contract"})  # a reply that can't be used is no fault of the paper's
    assert said.startswith(none + "The AI reader answered, but its answer couldn't be used. ") and stop.fix.href == "/setup/run/extract?look=again"
    assert "Sending a paper again may cost money again." in said and "files themselves" not in said


@pytest.mark.parametrize("error", [httpx.ReadError("x"), httpx.WriteError("x"), httpx.RemoteProtocolError("x"), httpx.ProxyError("x"), 504], ids=str)
def test_a_lost_connection_or_a_504_is_sent_once_and_three_in_a_row_stop_the_run(efx, error):
    _unverify(efx)
    models = _Models(_api_error(504, "DEADLINE_EXCEEDED") if error == 504 else error)
    rep = extract.run_extract(efx.cfg, _gemini(models), [_doc_id(efx, k) for k in GEMINI_DOCS])
    assert models.calls == 3  # one try for each paper: it may have been billed
    assert rep.stopped.startswith("Stopped: Gemini unavailable") and rep.left == 1
    assert list(rep.unanswered) == ["timeout" if error == 504 else "network"] and "billed" in next(iter(rep.skipped))


def _report(staged, to_read, unanswered=(), before=(), unread=()):
    rep = extract.ExtractReport(staged=staged)
    for why in before:
        rep.skip("d" * 16, why)
    rep.to_read = to_read
    for why in unread:
        rep.skip("d" * 16, why)
    rep.unanswered = dict.fromkeys(unanswered, 1)
    return rep


def test_a_run_that_read_some_of_its_papers_says_so_and_only_a_whole_one_is_done():
    from diagnoser import setup_reading

    assert setup_reading._not_all_read(_report(8, 8), "") is None
    assert setup_reading._not_all_read(_report(8, 8, before=["no profile assigned"]), "") is None
    assert setup_reading._not_all_read(_report(0, 0), "") is None
    stop = setup_reading._not_all_read(_report(1, 8, unread=["Gemini's reply wasn't JSON"] * 7), "")
    assert str(stop) == ("1 of 8 papers was read, and 7 were not. Something went wrong while reading them. Try again. If it says the same, ask the person "
                         "who set this up. What was read is ready for your review. The rest stay on the list, so nothing is lost.")
    assert (stop.read, stop.total, stop.fix.href) == (1, 8, "/setup/run/extract")  # the review is the second way on
    one = setup_reading._not_all_read(_report(1, 2, unread=["Gemini's reply wasn't JSON"]), "")
    assert str(one).startswith("1 of 2 papers was read, and 1 was not. Something went wrong while reading it.")


def test_every_reason_is_said_the_main_one_first():
    from diagnoser import setup_reading

    stop = setup_reading._not_all_read(_report(2, 6, unanswered=["request", "network"], unread=["file not found; run the inventory again"],
                                            before=["no profile assigned"]), "")
    at = [str(stop).index(x) for x in ("2 of 6 papers were read, and 4 were not. This computer couldn't reach", "For some of them it was something else: The AI reader refused",
                                       "Run Scan record folders again to refresh changed files.", "Other papers were left out from the start: Some skipped files need a person",
                                       "What was read is ready")]
    assert at == sorted(at) and stop.fix.href == "/setup/run/extract"
    # The papers that no reason covers are counted too: 4 weren't read, and the reasons account for 3.
    assert "Something went wrong while reading the other one. Try again." in str(stop) and str(stop).index("the other one") > at[2]
    stop = setup_reading._not_all_read(_report(0, 6, unanswered=["network"], unread=["Gemini unreachable (network); try later"] + ["Gemini's reply wasn't JSON"] * 5), "")
    assert "Something went wrong while reading the other 5." in str(stop)
    covered = _report(0, 4, unanswered=["quota reached"])  # the stop leaves the rest unread for the same reason
    covered.left = 4
    assert "Something went wrong" not in str(setup_reading._not_all_read(covered, ""))
    # What was left out from the start is never given as the reason for the papers it tried.
    stop = setup_reading._not_all_read(_report(1, 3, before=["no profile assigned"], unread=["Gemini's reply wasn't JSON"] * 2), "")
    assert str(stop).index("Something went wrong while reading them") < str(stop).index("left out from the start")
    assert stop.fix.href == "/setup/run/extract"


def test_a_cancel_while_gemini_is_retried_stops_the_run_with_nothing_skipped(efx):
    import threading

    from diagnoser import setup_reading
    from diagnoser.serve.page_base import ServeState
    from diagnoser.serve.tasks import TaskCancelled

    _unverify(efx)
    ev = threading.Event()
    models = _Models(_api_error(503, "UNAVAILABLE"))
    gemini = _gemini(models)
    gemini._sleep = lambda s: ev.set()  # the owner presses Cancel while the call waits to be tried again
    rep = extract.run_extract(efx.cfg, gemini, [_doc_id(efx, k) for k in GEMINI_DOCS], cancel=ev)
    assert rep.cancelled and models.calls == 1
    assert rep.skipped == {} and rep.staged == 0 and not rep.stopped
    assert not list((efx.data_root / "staging").glob("*/*.json"))

    ev.clear()
    gemini = _gemini(_Models(_api_error(503, "UNAVAILABLE")))
    gemini._sleep = lambda s: ev.set()
    state = ServeState(ctx=efx.ctx, port=54329, mode="real")
    with pytest.raises(TaskCancelled):
        setup_reading.run_extract_action(state, efx.ctx.load(), gemini, cancel=ev)


def test_requests_gemini_refuses_fail_their_own_documents_and_never_stop_the_run(efx):
    _unverify(efx)
    models = _Models(_api_error(400, "INVALID_ARGUMENT"))
    rep = extract.run_extract(efx.cfg, _gemini(models), [_doc_id(efx, k) for k in GEMINI_DOCS])
    assert models.calls == len(GEMINI_DOCS) and not rep.stopped
    assert rep.skipped == {"Gemini refused the request (HTTP 400); run it again by doc_id": len(GEMINI_DOCS)}
    # ... nor reset a count of Gemini being unavailable: 503, 400, 503, 503 stops on the last
    unavailable = [_api_error(503, "UNAVAILABLE")] * 3
    models = _Models(*unavailable, _api_error(400, "INVALID_ARGUMENT"), *unavailable, _api_error(503, "UNAVAILABLE"))
    rep = extract.run_extract(efx.cfg, _gemini(models), [_doc_id(efx, k) for k in GEMINI_DOCS])
    assert rep.stopped.startswith("Stopped: Gemini unavailable") and rep.left == 0


def test_a_stop_counts_only_the_documents_it_would_have_read(efx):
    _unverify(efx)
    docs = [_doc_id(efx, k) for k in GEMINI_DOCS]
    verified = efx.data_root / "verified" / "pa" / f"{docs[2]}.json"  # the third would be skipped as verified
    verified.parent.mkdir(parents=True, exist_ok=True)
    verified.write_text(json.dumps({"doc_id": docs[2]}), encoding="utf-8")
    rep = extract.run_extract(efx.cfg, _gemini(_Models(_api_error(429, "RESOURCE_EXHAUSTED"))), [*docs, "0" * 16])
    assert rep.left == len(docs) - 1  # not the verified one, nor the id the inventory doesn't hold


# ---- printed dates: one order, month first (ING-17), and ids that aren't dates (ING-18) ----------


def _us_panel(**labs_extra):
    rows = [
        {**r, "collected_at": when}
        for r, when in zip(PANEL, ["03/14/2025", "3-14-2025 08:15", "03.14.2025 8:15 PM", "14/03/2025", "20250314"], strict=False)
    ]
    return _reply(rows, doc_date="03/14/2025", follow_ups=[{"page": 1, "text": "repeat", "due_by": "09/12/2025"}], **labs_extra)


def test_us_printed_dates_are_read_month_first_and_verify_without_retyping(efx):
    from diagnoser import review_save, review_screen, review_words

    _unverify(efx)
    rep = extract.run_extract(efx.cfg, _fake(efx, {"letterhead": _us_panel()}), [_doc_id(efx, "letterhead")])
    assert rep.staged == 1, rep.problems
    s = _staged(efx, "letterhead")
    labs = s["record"]["lab_results"]
    assert s["record"]["doc_date"] == "2025-03-14"
    assert [lab["collected_at"] for lab in labs] == ["2025-03-14", "2025-03-14T08:15", "2025-03-14T20:15", "14/03/2025", "2025-03-14"]
    assert s["record"]["follow_ups"][0]["due_by"] == "2025-09-12"
    assert {(r["table"], r["i"], r["printed"]) for r in s["date_reads"]} == {
        ("record", None, "03/14/2025"), ("lab_results", 0, "03/14/2025"), ("lab_results", 1, "3-14-2025 08:15"),
        ("lab_results", 2, "03.14.2025 8:15 PM"), ("follow_ups", 0, "09/12/2025"),
    }

    m = review_screen.screen(efx.data_root, "pa", _doc_id(efx, "letterhead"))
    assert (m["doc"]["doc_date"], m["doc_date_read"]) == ("2025-03-14", "03/14/2025")
    assert [lab["date_read"] for lab in m["labs"]] == ["03/14/2025", "3-14-2025 08:15", "03.14.2025 8:15 PM", None, None]
    assert m["others"][0]["rows"][0]["date_read"] == "09/12/2025"

    # A day-first date is never swapped: verify refuses it until the owner types the day.
    form = {f: m["doc"][f] for f in review_words.DOC_FIELDS}
    for lab in m["labs"]:
        form |= {f"lab-{lab['i']}-{f}": v for f, v in lab["values"].items()}
    form |= {f"fu-0-{f}": v for f, v in m["others"][0]["rows"][0]["values"].items()}
    with pytest.raises(extract.UserError, match="lab row 4: the collection date isn't YYYY-MM-DD"):
        review_save.verify(efx.data_root, "pa", _doc_id(efx, "letterhead"), form, "desktop")
    review_save.verify(efx.data_root, "pa", _doc_id(efx, "letterhead"), form | {"lab-3-collected_at": "2025-03-14"}, "desktop")


def test_a_date_verify_would_refuse_is_marked_on_the_screen_until_it_is_fixed(efx):
    from diagnoser import review_queue, review_screen, review_words

    _unverify(efx)
    doc = _doc_id(efx, "letterhead")
    reply = _reply(
        [{**r, "collected_at": w} for r, w in zip(PANEL, ["03/14/25", "2025/03/14", "14/03/2025", "14/03/25", "2025-03-14T08:15"], strict=False)],
        doc_date="31.12.2024", follow_ups=[{"page": 1, "text": "repeat", "due_by": w} for w in ("09/12/27", "2027/09/12")],
    )
    extract.run_extract(efx.cfg, _fake(efx, {"letterhead": reply}), [doc])
    label = review_words.CHECK_LABELS["date_unread"]
    m = review_screen.screen(efx.data_root, "pa", doc)
    assert [lab["values"]["collected_at"] for lab in m["labs"]] == ["2025-03-14", "2025-03-14", "14/03/2025", "14/03/25", "2025-03-14T08:15"]
    assert [lab["date_read"] for lab in m["labs"]] == ["03/14/25", None, None, None, None]
    assert [label in lab["checks"] for lab in m["labs"]] == [False, False, True, True, False]
    due = m["others"][0]["rows"]
    assert [r["values"]["due_by"] for r in due] == ["09/12/27", "2027-09-12"]  # a due date can lie ahead: no century is guessed
    assert [r["checks"] for r in due] == [[label], []]
    assert m["doc_date_check"] == label
    (item,) = [q for q in review_queue.queue_items(efx.data_root) if q["doc_id"] == doc]
    assert item["flagged"] == len(_staged(efx, "letterhead")["checks"]) + 4

    fixed = {"doc_date": "2024-12-31", "lab-2-collected_at": "2025-03-14", "lab-3-collected_at": "2025-02-30", "fu-0-due_by": "2027-09-12"}
    m = review_screen.screen(efx.data_root, "pa", doc, typed=fixed)
    assert [label in lab["checks"] for lab in m["labs"]] == [False, False, False, True, False]  # 30 February is still refused
    assert m["doc_date_check"] is None and m["others"][0]["rows"][0]["checks"] == []


def test_a_changed_date_no_longer_says_it_was_read_from_the_print(efx):
    from diagnoser import review_screen

    extract.run_extract(efx.cfg, _fake(efx, {"letterhead": _us_panel()}), [_doc_id(efx, "letterhead")])
    m = review_screen.screen(efx.data_root, "pa", _doc_id(efx, "letterhead"), typed={"lab-0-collected_at": "2025-03-15", "doc_date": "2025-03-14"})
    assert m["labs"][0]["date_read"] is None and m["doc_date_read"] == "03/14/2025"


# ---- missing results on PDFs and scans --------------------------------------------------


def test_unread_result_rows_catches_missing_rows_and_ignores_legends():
    from diagnoser.checks import unread_result_rows

    words = {
        1: (
            _row("Glucose", "91", "mg/dL", "(70-99)", y=0)
            + _row("Potassium", "4.2", "mmol/L", "(3.5-5.1)", y=20)
            + _row("LDL", "112", "mg/dL", "<100", y=40)
            + _row("Borderline", "high:", "200-239", y=60)
            + _row("High:", ">=240", y=80)
            + _row("Stage", "2:", "60-89", y=100)
            + _row("Male", "13.5-17.5", y=120)
            + _row("Collected:", "03/14/2025", y=140)
        )
    }
    # All three result rows read -> nothing unread.
    all_read = [
        {"page": 1, "analyte": "Glucose", "value": "91"},
        {"page": 1, "analyte": "Potassium", "value": "4.2"},
        {"page": 1, "analyte": "LDL", "value": "112"},
    ]
    assert unread_result_rows(all_read, [], words) == []

    # Two rows dropped (Potassium and LDL comparator range) -> count 2, page only.
    assert unread_result_rows([all_read[0]], [], words) == [{"page": 1, "count": 2}]


def test_extract_stages_unread_row_counts_without_values_for_pdf_and_scan(efx):
    # Digital PDF missing 2 rows of PANEL.
    doc = _doc_id(efx, "letterhead")
    rep = extract.run_extract(efx.cfg, _fake(efx, {"letterhead": _reply(PANEL[:3])}), [doc])
    staged = _staged(efx, "letterhead")
    assert staged["unread_rows"] == [{"page": 1, "count": 2}]
    assert rep.unread_rows == 2
    assert rep.checks["unread_result_row"] == 2
    text = json.dumps(staged["unread_rows"]) + "\n".join(extract.summary(rep))
    assert "2 results-table row(s)" in text
    assert "Creatinine" not in text and "0.98" not in text and "Glucose" not in text

    # Scan page with an unread row also reports unread_rows.
    scan_doc = _doc_id(efx, "scan")
    words = {1: _row("Glucose", "91", "mg/dL", "(70-99)", y=0) + _row("Sodium", "140", "mmol/L", "(136-145)", y=20)}

    class TwoRowOCR:
        name = "fakeocr"

        def version(self):
            return "1.0"

        def read(self, _png):
            return words[1]

    scan_rep = extract.run_extract(
        efx.cfg,
        _fake(efx, {"scan": _reply([{"page": 1, "analyte": "Glucose", "value": "91", "unit": "mg/dL", "ref_range": "70-99"}])}),
        [scan_doc],
        engine=TwoRowOCR(),
    )
    assert _staged(efx, "scan")["unread_rows"] == [{"page": 1, "count": 1}]
    assert scan_rep.unread_rows == 1


# ---- dates and wrong-person checks ------------------------------------------------------


def test_check_dates_flags_unprinted_date_and_swapped_column():
    from diagnoser.checks import check_dates, page_dates
    from diagnoser.ocr import Word

    # Multi-date cumulative table with aligned column x positions.
    words = {
        1: [
            Word("DOB:", 1.0, (0, 0, 25, 10)),
            Word("1985-06-15", 1.0, (30, 0, 90, 10)),
            Word("Test", 1.0, (0, 20, 40, 30)),
            Word("03/14/2025", 1.0, (120, 20, 180, 30)),
            Word("01/10/2025", 1.0, (220, 20, 280, 30)),
            Word("Glucose", 1.0, (0, 40, 50, 50)),
            Word("91", 1.0, (140, 40, 160, 50)),
            Word("104", 1.0, (240, 40, 260, 50)),
            Word("Sodium", 1.0, (0, 60, 50, 70)),
            Word("140", 1.0, (140, 60, 160, 70)),
            Word("140", 1.0, (240, 60, 260, 70)),
        ],
        2: [
            Word("Potassium", 1.0, (0, 20, 60, 30)),
            Word("4.2", 1.0, (140, 20, 160, 30)),
        ],
    }
    p1_dates = page_dates(words[1], skip_dates={"1990-01-02"})
    assert [d.iso for d in p1_dates] == ["2025-03-14", "2025-01-10"]  # DOB skipped

    # Aligned rows + page 2 inheriting page 1's printed date -> clean.
    clean = [
        {"page": 1, "analyte": "Glucose", "value": "91", "collected_at": "2025-03-14"},
        {"page": 1, "analyte": "Glucose", "value": "104", "collected_at": "2025-01-10"},
        {"page": 1, "analyte": "Sodium", "value": "140", "collected_at": "2025-03-14"},
        {"page": 2, "analyte": "Potassium", "value": "4.2", "collected_at": "2025-03-14"},
    ]
    checks, cands = check_dates(clean, [], words, skip_dates={"1990-01-02"})
    assert checks == []
    assert cands == ["2025-01-10", "2025-03-14"]

    # Swapped column date on Glucose + unprinted date on Potassium.
    bad = [
        {"page": 1, "analyte": "Glucose", "value": "91", "collected_at": "2025-01-10"},
        {"page": 2, "analyte": "Potassium", "value": "4.2", "collected_at": "2025-03-19"},
    ]
    bad_checks, _ = check_dates(bad, [], words)
    assert [(c.index, c.kind) for c in bad_checks] == [
        (0, "date_from_other_column"),
        (1, "collection_date_not_printed"),
    ]


def test_page_dates_skips_skip_dates_and_marks_collected():
    from diagnoser.checks import page_dates
    from diagnoser.ocr import Word

    ws = [
        Word("Collected:", 1.0, (0, 0, 60, 10)),
        Word("03/14/2025", 1.0, (65, 0, 125, 10)),
        Word("Printed:", 1.0, (150, 0, 200, 10)),
        Word("03/16/2025", 1.0, (205, 0, 265, 10)),
        Word("Born:", 1.0, (0, 20, 30, 30)),
        Word("04/05/1980", 1.0, (35, 20, 95, 30)),
        Word("Ref:", 1.0, (0, 40, 25, 50)),
        Word("20250314", 1.0, (30, 40, 90, 50)),
    ]
    found = page_dates(ws, skip_dates={"1980-04-05"})
    assert [(d.iso, d.labelled_collected) for d in found] == [("2025-03-14", True), ("2025-03-16", False)]


def test_check_wrong_person_matches_other_profile_only():
    from diagnoser.checks import check_wrong_person

    identities = {
        "profiles": {
            "pa": {"names": ["Quillon Testperson"]},
            "pb": {"names": ["Alex Testperson", "Averlyn"]},
        }
    }
    # Another profile sharing surname, without own name -> flagged.
    assert check_wrong_person("Patient: Alex Testperson", "pa", identities) == ["pb"]
    # With optional middle initial -> still flagged.
    assert check_wrong_person("Patient: Alex M. Testperson", "pa", identities) == ["pb"]
    # Own name plus spouse as emergency contact -> clean.
    assert check_wrong_person("Patient: Quillon Testperson\nEmergency: Alex Testperson", "pa", identities) == []
    # Single word matching part of own name ("Testperson") isn't flagged as another person.
    assert check_wrong_person("Lab for Testperson", "pa", {"profiles": {"pa": {"names": ["Quillon Testperson"]}, "pb": {"names": ["Testperson"]}}}) == []
    # Lowercase ordinary word doesn't match single-word name.
    assert check_wrong_person("patient averlyn mentioned", "pa", identities) == []


def test_extract_records_wrong_person_token_only_without_names(efx):
    from diagnoser.ocr import Word

    doc = _doc_id(efx, "scan")

    class WrongPersonOCR:
        name = "fakeocr"

        def version(self):
            return "1.0"

        def read(self, _png):
            return [
                Word("Patient:", 1.0, (0, 0, 50, 10)),
                Word("Averlyn", 1.0, (55, 0, 100, 10)),
                Word("Samplewood", 1.0, (105, 0, 170, 10)),
            ]

    rep = extract.run_extract(
        efx.cfg,
        _fake(efx, {"scan": _reply([])}),
        [doc],
        engine=WrongPersonOCR(),
    )
    staged = _staged(efx, "scan")
    assert staged["wrong_person"] == ["pb"]
    assert rep.checks["wrong_person"] == 1
    out = json.dumps(staged["wrong_person"]) + "\n".join(extract.summary(rep))
    assert "Averlyn" not in out and "Samplewood" not in out


def test_run_extract_progress_excludes_already_verified_docs(efx):
    from diagnoser.fixtures import _NoWordsEngine

    doc_new = _doc_id(efx, "scan")
    doc_done = _doc_id(efx, "digital")
    vdir = efx.data_root / "verified" / "pa"
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / f"{doc_done}.json").write_text(
        json.dumps({"doc_type": "lab_report", "doc_date": "2026-01-01", "source_kind": "digital", "pages": 1, "revision": 1}),
        encoding="utf-8",
    )
    ticks: list[tuple[int, int, int]] = []
    extract.run_extract(
        efx.cfg,
        _fake(efx, {"scan": _reply([])}),
        [doc_done, doc_new],
        engine=_NoWordsEngine(),
        on_progress=lambda *t: ticks.append(t),
    )
    assert ticks == [(0, 1, 0), (1, 1, 1)]



