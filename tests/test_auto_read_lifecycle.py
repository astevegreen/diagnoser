"""Tests for PR B2: auto-read extract path, review lifecycle, and verified-status audit."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from diagnoser import (
    differential_record, events, extract, missing_records, rebuild, review_queue, review_rulings, review_save,
    review_screen, rowkey, trust,
)
from diagnoser.contract import PROMPT_VERSION
from diagnoser.errors import UserError
from diagnoser.pdflib import pymupdf
from diagnoser.scrub import Scrubber


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _lab(name: str = "Glucose", val: float = 92.0, *, low: float = 70.0, high: float = 99.0, collected: str = "2026-03-14") -> dict:
    return {
        "page": 1,
        "collected_at": collected,
        "vendor": "SynthLab",
        "analyte_raw": name,
        "value_raw": str(val),
        "value_num": val,
        "unit_raw": "mg/dL",
        "ref_low": low,
        "ref_high": high,
    }


def _reviewed_seed(root: Path, doc_id: str = "0000111122223333") -> None:
    _write_json(
        root / "verified" / "pa" / f"{doc_id}.json",
        {
            "doc_id": doc_id,
            "source_kind": "digital",
            "doc_type": "lab_report",
            "doc_date": "2026-01-10",
            "facility": "SynthLab",
            "pages": 1,
            "authored_by": "provider",
            "revision": 1,
            "machine": "desktop",
            "verified_at": "2026-01-11T10:00:00Z",
            "lab_results": [_lab("Sodium", 140.0, low=136.0, high=145.0, collected="2026-01-10")],
        },
    )


def _auto_pair(root: Path, doc_id: str = "00000000aaaabbbb", *, labs: list[dict] | None = None, checks: list[dict] | None = None) -> tuple[dict, dict]:
    lab_list = labs if labs is not None else [_lab("Glucose", 92.0), _lab("Sodium", 140.0, low=136.0, high=145.0)]
    reading = {
        "reader": "gemini",
        "model": "test-model-1",
        "prompt_version": PROMPT_VERSION,
        "checks_version": trust.CHECKS_VERSION,
        "checks": checks or [],
        "unread_pages": [],
        "candidate_dates_count": 1,
        "lab_key": "synthlab",
    }
    vrec = {
        "doc_id": doc_id,
        "source_kind": "digital",
        "doc_type": "lab_report",
        "doc_date": "2026-03-14",
        "facility": "SynthLab",
        "pages": 1,
        "authored_by": "provider",
        "revision": 1,
        "machine": "desktop",
        "lab_results": lab_list,
        "reading": reading,
    }
    srec = {
        "doc_id": doc_id,
        "profile": "pa",
        "sha256": "a" * 64,
        "status": "auto_read",
        "checks": checks or [],
        "record": {k: v for k, v in vrec.items() if k not in ("revision", "machine", "reading")},
    }
    _write_json(root / "verified" / "pa" / f"{doc_id}.json", vrec)
    _write_json(root / "staging" / "pa" / f"{doc_id}.json", srec)
    return vrec, srec


def _qualify(root: Path, model: str = "test-model-1") -> None:
    trust.record_qualification(
        root,
        reader="gemini",
        model=model,
        prompt_version=PROMPT_VERSION,
        checks_version=trust.CHECKS_VERSION,
        passed=True,
    )


def _make_lab_pdf(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as doc:
        page = doc.new_page(width=612, height=792)
        page.insert_text((40, 72), "Patient: Quillon Testperson", fontsize=10)
        page.insert_text((40, 94), "Collected: 03/14/2026", fontsize=10)
        page.insert_text((40, 116), "Glucose   91   mg/dL   70-99", fontsize=10)
        doc.save(path)


def test_extract_maybe_auto_read_off_and_on(fx):
    root = fx.data_root
    _reviewed_seed(root)
    _qualify(root, model="fake-1")

    doc_id = "1234567890abcdef"
    pdf_path = fx.base / "lab.pdf"
    _make_lab_pdf(pdf_path)

    staging_path = root / "staging" / "pa" / f"{doc_id}.json"
    _write_json(
        staging_path,
        {
            "doc_id": doc_id,
            "profile": "pa",
            "sha256": "b" * 64,
            "status": "staged",
            "checks": [],
            "record": {
                "doc_id": doc_id,
                "source_kind": "digital",
                "doc_type": "lab_report",
                "doc_date": "2026-03-14",
                "facility": "SynthLab",
                "pages": 1,
                "authored_by": "provider",
                "lab_results": [_lab("Glucose", 91.0)],
            },
        },
    )
    scrub = Scrubber.from_identities(root / "private" / "identities.json")

    def write(**more):
        _write_json(staging_path, json.loads(staging_path.read_text(encoding="utf-8")) | more)

    # A paper whose name was never compared with the household's waits for a person, and so does one filed here by hand,
    # and one staged by a version that didn't check its medicines and allergies against the paper.
    for more in ({}, {"name_looked_at": True, "filed_by_hand": True}, {"filed_by_hand": False}, {"checks_run": []}):
        write(**more)
        assert extract._maybe_auto_read(root, "pa", doc_id, staging_path, model="fake-1", unread=[], candidates=["2026-03-14"], wrong=[],
                                        scrub=scrub, machine="desktop") is False
    write(checks_run=list(extract.STAGED_CHECKS))

    promoted = extract._maybe_auto_read(
        root, "pa", doc_id, staging_path,
        model="fake-1", unread=[], candidates=["2026-03-14"], wrong=[],
        scrub=scrub, machine="desktop",
    )
    assert promoted is True
    vp = root / "verified" / "pa" / f"{doc_id}.json"
    assert vp.is_file()
    vrec = json.loads(vp.read_text(encoding="utf-8"))
    assert not vrec.get("verified_at")
    assert vrec["reading"]["model"] == "fake-1"
    assert json.loads(staging_path.read_text(encoding="utf-8"))["status"] == "auto_read"

    # Calling again does not overwrite existing verified file
    assert extract._maybe_auto_read(
        root, "pa", doc_id, staging_path,
        model="fake-1", unread=[], candidates=["2026-03-14"], wrong=[],
        scrub=scrub, machine="desktop",
    ) is False

    # Wrong person / multiple candidate dates / unread page / non-digital / self-authored / not a lab's report / a record that
    # doesn't check out do NOT auto-read, and none of them stops the extraction
    for label, overrides, kw in (
        ("scan", {"source_kind": "scan"}, {}),
        ("self", {"authored_by": "self"}, {}),
        ("letter", {"doc_type": "letter"}, {}),
        ("odd_row", {"lab_results": [_lab("Glucose", 91.0) | {"made_up": 1}]}, {}),
        ("wrong_person", {}, {"wrong": ["pb"]}),
        ("multi_dates", {}, {"candidates": ["2026-03-14", "2026-03-15"]}),
        ("unread_page", {}, {"unread": [{"page": 1, "count": 1}]}),
    ):
        did = f"222222222222222{len(label) % 10}"
        sp = root / "staging" / "pa" / f"{did}.json"
        rec_payload = {
            "doc_id": did,
            "source_kind": "digital",
            "doc_type": "lab_report",
            "doc_date": "2026-03-14",
            "facility": "SynthLab",
            "pages": 1,
            "authored_by": "provider",
            "lab_results": [_lab("Glucose", 91.0)],
        } | overrides
        _write_json(sp, {"doc_id": did, "profile": "pa", "sha256": "c" * 64, "status": "staged", "checks": [], "record": rec_payload,
                         "name_looked_at": True, "checks_run": list(extract.STAGED_CHECKS)})
        assert extract._maybe_auto_read(
            root, "pa", did, sp,
            model="fake-1",
            unread=kw.get("unread", []),
            candidates=kw.get("candidates", ["2026-03-14"]),
            wrong=kw.get("wrong", []),
            scrub=scrub,
            machine="desktop",
        ) is False, label
        assert not (root / "verified" / "pa" / f"{did}.json").exists()

    # Cross-profile rejection suspends (synthlab, fake-1) for pa too
    events.append(
        root, "pb", "desktop",
        events.new(trust.ROW_REJECTED, doc_id=doc_id, table="lab_results", row_key="1-00000000.0000000000000000.0", lab_key="synthlab", model="fake-1"),
    )
    did_susp = "3333333333333333"
    sp_susp = root / "staging" / "pa" / f"{did_susp}.json"
    _write_json(sp_susp, {
        "doc_id": did_susp, "profile": "pa", "sha256": "d" * 64, "status": "staged", "checks": [], "name_looked_at": True,
        "checks_run": list(extract.STAGED_CHECKS),
        "record": {
            "doc_id": did_susp, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2026-03-14",
            "facility": "SynthLab", "pages": 1, "authored_by": "provider", "lab_results": [_lab("Glucose", 91.0)],
        },
    })
    assert extract._maybe_auto_read(
        root, "pa", did_susp, sp_susp,
        model="fake-1", unread=[], candidates=["2026-03-14"], wrong=[],
        scrub=scrub, machine="desktop",
    ) is False


def test_review_queue_progress_and_toggle_off_without_moving_files(fx):
    root = fx.data_root
    _reviewed_seed(root)
    _qualify(root)
    doc_id = "00000000aaaabbbb"
    _auto_pair(root, doc_id)

    # auto_read=True -> 0 held rows, so doc is NOT in waiting queue
    assert review_queue.queue(root, auto_read=True) == []
    assert review_queue.progress_counts(root, auto_read=True)["waiting"] == 0
    assert len(review_queue.sample_items(root, auto_read=True)) == 2

    # auto_read=False -> all unconfirmed rows return to needs_review without moving files
    assert review_queue.queue(root, auto_read=False) == [("pa", doc_id)]
    qitems = review_queue.queue_items(root, auto_read=False)
    assert qitems[0]["auto_read_held"] == 2
    assert qitems[0]["auto_read_promoted"] == 0
    assert review_queue.progress_counts(root, auto_read=False)["waiting"] == 1
    assert (root / "verified" / "pa" / f"{doc_id}.json").is_file()


def test_verify_revises_auto_read_doc_preserving_row_confirmed_and_dismiss_works(fx, monkeypatch):
    root = fx.data_root
    _reviewed_seed(root)
    _qualify(root)
    doc_id = "00000000aaaabbbb"
    vrec, _ = _auto_pair(root, doc_id)
    rk0 = rowkey.keys(vrec, "lab_results")[0]
    ev_conf = review_rulings.confirm_row(root, "pa", doc_id, "lab_results", rk0, "desktop")
    assert ev_conf["kind"] == trust.ROW_CONFIRMED

    # Verify revises rev 1 -> rev 2 and emits document_revised with from/to/rows
    form = {
        "doc_type": "lab_report",
        "doc_date": "2026-03-14",
        "authored_by": "provider",
        "lab-0-analyte_raw": "Glucose",
        "lab-0-value_raw": "93.0",
        "lab-0-unit_raw": "mg/dL",
        "lab-0-ref_low": "70.0",
        "lab-0-ref_high": "99.0",
        "lab-0-collected_at": "2026-03-14",
        "lab-1-analyte_raw": "Sodium",
        "lab-1-value_raw": "140.0",
        "lab-1-unit_raw": "mg/dL",
        "lab-1-ref_low": "136.0",
        "lab-1-ref_high": "145.0",
        "lab-1-collected_at": "2026-03-14",
    }
    ev = review_save.verify(root, "pa", doc_id, form, "desktop")
    assert ev["kind"] == "document_revised"
    assert ev["revision"] == 2
    assert "from" in ev and "to" in ev and "rows" in ev
    assert "unchecked_rows" in ev
    updated = json.loads((root / "verified" / "pa" / f"{doc_id}.json").read_text(encoding="utf-8"))
    assert "reading" not in updated and updated.get("verified_at")

    # row_confirmed traces through document_revised lineage onto rev 2 row 0
    confirmed, _, _ = trust.from_events([(1, ev_conf), (1, ev)], {doc_id: updated})
    assert confirmed == {(1, doc_id, "lab_results"): {0}}

    # Already human-verified doc still refuses verify() and dismiss()
    with pytest.raises(UserError, match="already verified"):
        review_save.verify(root, "pa", doc_id, form, "desktop")
    with pytest.raises(UserError, match="already verified"):
        review_save.dismiss(root, "pa", doc_id, "desktop")

    # Dismissing an unconfirmed auto-read doc rolls back verified/ + staging if append_event fails
    doc2 = "00000001ccccdddd"
    _auto_pair(root, doc2)
    orig_append = events.append
    def _boom(*_a, **_kw):
        raise OSError("disk full")
    monkeypatch.setattr(review_save, "append_event", _boom)
    with pytest.raises(OSError):
        review_save.dismiss(root, "pa", doc2, "desktop", reason="duplicate scan")
    assert (root / "verified" / "pa" / f"{doc2}.json").exists()
    assert json.loads((root / "staging" / "pa" / f"{doc2}.json").read_text(encoding="utf-8"))["status"] == "auto_read"
    monkeypatch.setattr(review_save, "append_event", orig_append)

    d_ev = review_save.dismiss(root, "pa", doc2, "desktop", reason="duplicate scan")
    assert d_ev["kind"] == "document_dismissed"
    assert not (root / "verified" / "pa" / f"{doc2}.json").exists()
    assert json.loads((root / "staging" / "pa" / f"{doc2}.json").read_text(encoding="utf-8"))["status"] == "skipped"


def test_reject_row_suspends_lab_model_and_audit_checks_exclude_unverified_auto_docs(fx):
    root = fx.data_root
    _reviewed_seed(root)
    _qualify(root)
    doc_id = "00000000aaaabbbb"
    vrec, _ = _auto_pair(root, doc_id)
    rk0 = rowkey.keys(vrec, "lab_results")[0]

    # Validation guards on confirm_row / reject_row
    with pytest.raises(UserError, match="lab or measurement"):
        review_rulings.confirm_row(root, "pa", doc_id, "conditions", rk0, "desktop")
    with pytest.raises(UserError, match="lab or measurement"):
        review_rulings.reject_row(root, "pa", doc_id, "conditions", rk0, "desktop")
    with pytest.raises(UserError, match="not an auto-read"):
        review_rulings.confirm_row(root, "pa", "0000111122223333", "lab_results", rk0, "desktop")
    with pytest.raises(UserError, match="no longer on the current revision"):
        review_rulings.confirm_row(root, "pa", doc_id, "lab_results", "1-00000000.0000000000000000.0", "desktop")
    ident_name = json.loads((root / "private" / "identities.json").read_text(encoding="utf-8"))["profiles"]["pa"]["names"][0]
    with pytest.raises(UserError, match="identifier"):
        review_rulings.reject_row(root, "pa", doc_id, "lab_results", rk0, "desktop", reason=f"{ident_name} mismatch")

    # Reject row 0 -> suspends (synthlab, test-model-1), returning doc to waiting queue even with auto_read=True
    ev_rej = review_rulings.reject_row(root, "pa", doc_id, "lab_results", rk0, "desktop", reason="wrong digit")
    assert ev_rej["kind"] == trust.ROW_REJECTED
    assert ev_rej["lab_key"] == "synthlab"
    assert ev_rej["model"] == "test-model-1"
    assert review_queue.queue(root, auto_read=True) == [("pa", doc_id)]

    # Rebuild while suspended: doc has verified_at=NULL, held_rows=2, auto_read_rows=0
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        rebuild.build(conn, root, auto_read=True)
        # missing_records excludes unverified auto-read docs from narrative report loading and documents count,
        # and counts 100%-held auto-read docs under unread.
        mr_docs = missing_records._load(conn, "pa")
        assert "0000111122223333" in mr_docs
        assert doc_id not in mr_docs
        cov = missing_records.coverage(conn, "pa")
        assert cov["documents"] == len(mr_docs)
        assert cov["unread"] == 1

        # differential_record refuses citing a 100%-held auto-read document
        pid = conn.execute("SELECT profile_id FROM profiles WHERE token = 'pa'").fetchone()[0]
        with pytest.raises(UserError, match="held for review"):
            differential_record._document(conn, pid, doc_id, {"page": 1}, "finding 1")
    finally:
        conn.close()


def test_a_letter_quoting_results_is_neither_auto_read_nor_a_labs_first_review():
    seen = {"doc_id": "0000111122223333", "source_kind": "digital", "authored_by": "provider", "facility": "SynthLab",
            "verified_at": "2026-01-11T10:00:00Z", "lab_results": [_lab()]}
    assert trust.first_doc_reviewed_labs({"a": seen | {"doc_type": "lab_panel"}}) == {"synthlab"}
    assert trust.first_doc_reviewed_labs({"a": seen | {"doc_type": "letter"}}) == set()


def test_a_letter_already_saved_as_read_automatically_goes_back_to_review(fx):
    root = fx.data_root
    _reviewed_seed(root)
    _qualify(root)
    vrec, _ = _auto_pair(root)
    assert review_queue.queue(root, auto_read=True) == []
    _write_json(root / "verified" / "pa" / f"{vrec['doc_id']}.json", vrec | {"doc_type": "letter"})
    assert review_queue.queue(root, auto_read=True) == [("pa", vrec["doc_id"])]


def test_confirming_a_sampled_row_does_not_bring_up_the_next(fx):
    root = fx.data_root
    _reviewed_seed(root)
    _qualify(root)
    vrec, _ = _auto_pair(root, labs=[_lab("Glucose", 90.0 + i) for i in range(8)])
    keys = rowkey.keys(vrec, "lab_results")
    shown = lambda: [s["index"] for s in review_queue.sample_items(root, auto_read=True)]  # noqa: E731
    assert shown() == [0, 1, 2, 3, 4]
    for n, left in ((1, [0, 2, 3, 4]), (0, [2, 3, 4])):
        review_rulings.confirm_row(root, "pa", vrec["doc_id"], "lab_results", keys[n], "desktop")
        assert shown() == left
    assert review_queue.sample_items(root, auto_read=False) == []


def test_a_correction_keeps_the_warnings_nobody_has_answered(fx):
    root = fx.data_root
    checks = [{"table": "lab_results", "index": 1, "page": 1, "kind": "value_not_on_page"}, {"kind": "multiple_candidate_dates"}]
    vrec, _ = _auto_pair(root, checks=checks)
    review_save.reopen(root, "pa", vrec["doc_id"], "desktop")
    model = review_screen.screen(root, "pa", vrec["doc_id"])
    assert [bool(r["checks"]) for r in model["labs"]] == [False, True] and model["folded"] == {}
    # Once a person has verified it, the warning was answered and a later correction starts clean.
    form = {f: str(v) for f, v in model["doc"].items()} | {f"lab-{r['i']}-{f}": v for r in model["labs"] for f, v in r["values"].items()}
    review_save.verify(root, "pa", vrec["doc_id"], form, "desktop")
    review_save.reopen(root, "pa", vrec["doc_id"], "desktop")
    assert not any(r["checks"] for r in review_screen.screen(root, "pa", vrec["doc_id"])["labs"])


def test_the_position_on_a_review_page_counts_as_the_queue_does(fx):
    root = fx.data_root
    _reviewed_seed(root)
    _qualify(root)
    _auto_pair(root)  # every row is used on trust, so it isn't waiting while auto-read is on
    held, _ = _auto_pair(root, "00000001ccccdddd", checks=[{"table": "lab_results", "index": 0, "page": 1, "kind": "value_not_on_page"}])
    for on, total in ((True, 1), (False, 2)):
        fx.cfg.auto_read_digital_labs = on
        model = review_screen.screen(root, "pa", held["doc_id"], cfg=fx.cfg)
        assert (model["total"], model["progress"]["waiting"]) == (total, total)


@pytest.mark.parametrize(("day", "tier"), [("2026-01-10", "auto_read"), ("2026-01-10T08:10:00Z", "auto_read"), ("14/03/2025", "needs_review"),
                                           ("2026-02-30", "needs_review"), ("2026-01", "needs_review")])
def test_a_row_is_read_automatically_only_with_a_real_day(fx, day, tier):
    root = fx.data_root
    _reviewed_seed(root)
    _qualify(root)
    vrec, _ = _auto_pair(root, labs=[_lab() | {"collected_at": day}])
    tiers = trust.derive_document_tiers(vrec["doc_id"], vrec, enabled=True, confirmed_rows={}, qualifications=trust.load_qualifications(root),
                                        reviewed_labs={"synthlab"}, suspended=set(), wrong_docs=set())
    assert tiers["lab_results"] == [tier]
