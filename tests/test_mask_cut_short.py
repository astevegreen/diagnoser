"""Masking a detail everywhere (`review_mask.mask_and_rescrub`), stopped before or after each file that it writes: the computer
goes off there, or a program holds the file. Every person and paper here is made up."""

from __future__ import annotations

import json
import shutil

import pytest

from diagnoser import events, rebuild, review_files, review_form, review_mask, review_save, rowdrop, rowkey
from test_review_privacy_and_preview import _stage_custom, _write_verified

WORD = "Zoravex"
WAITS, CHECKED, REOPENED = "a000000000000001", "b000000000000002", "c000000000000003"
TSH = {"page": 1, "analyte_raw": "TSH", "value_raw": "2.0", "value_num": 2.0, "unit_raw": "mIU/L"}
NAMED = {"page": 1, "analyte_raw": f"{WORD} Panel", "value_raw": "9.0", "value_num": 9.0}


class Off(BaseException):
    """The computer went off: nothing after it runs, no clearing up either."""


@pytest.fixture
def papers(fx):
    """One that waits with a draft, one checked with a result taken out by hand, and one being corrected."""
    root = fx.data_root
    _stage_custom(fx, "pa", WAITS, {"source_kind": "digital", "doc_type": "visit_note", "doc_date": "2025-04-01", "pages": 1,
                                    "facility": f"{WORD} Clinic", "lab_results": [NAMED, TSH]})
    review_form.save_draft(root, "pa", WAITS, {"doc_type": "visit_note", "doc_date": "2025-04-01", "lab-0-analyte_raw": f"{WORD} Panel",
                                               "lab-0-value_raw": "9.0", "lab-1-analyte_raw": "TSH", "lab-1-value_raw": "2.5"})
    _write_verified(fx, "pa", CHECKED, {"facility": f"{WORD} Hospital", "lab_results": [NAMED, TSH]})
    rowdrop.act(root, "pa", CHECKED, {"action": "drop", "table": "lab_results", "row": "1"}, "desktop")
    _write_verified(fx, "pb", REOPENED, {"conditions": [{"page": 1, "label": f"History of {WORD} exposure", "status": "active"}]})
    review_save.reopen(root, "pb", REOPENED, "desktop")
    return fx


def _mask(fx):
    return review_mask.mask_and_rescrub(fx.data_root, "pa", WORD, "names", "desktop", now="2026-12-07T12:00:00Z")


def _files(fx) -> dict[str, object]:
    """Every file that masking may touch here, and the log without its entries' random ids."""
    root = fx.data_root
    out = {"private/identities.json": json.loads((root / "private" / "identities.json").read_text(encoding="utf-8"))}
    for path in sorted(p for doc in (WAITS, CHECKED, REOPENED) for top in ("staging", "verified") for p in (root / top).glob(f"*/{doc}.json")):
        out[path.relative_to(root).as_posix()] = json.loads(path.read_text(encoding="utf-8"))
    out["log"] = [{k: v for k, v in ev.items() if k != "id"} for _who, ev in events.read(root, (rowkey.REVISED,))]
    return out


def _stop(monkeypatch, at: int, how: str) -> list[str]:
    """Stop at the write numbered `at`: "held" before it, "off" after it. Returns what is written, filled in as it goes."""
    wrote = []

    def on(real, name):
        def write(*args):
            n = len(wrote)
            wrote.append(name(args))
            if n == at and how == "held":
                raise PermissionError(13, "held")
            real(*args)
            if n == at:
                raise Off
        return write

    monkeypatch.setattr(review_mask, "atomic_write_text", on(review_mask.atomic_write_text, lambda a: " ".join(a[0].relative_to(a[0].parents[2]).parts[::2])))
    monkeypatch.setattr(review_mask, "append_event", on(review_mask.append_event, lambda a: f"log {a[3]['doc_id']}"))
    return wrote


LIST = "the privacy list"
WRITES = [LIST, f"staging {WAITS}.json", f"staging {REOPENED}.json", f"verified {CHECKED}.json", f"log {CHECKED}",
          f"verified {REOPENED}.json", f"log {REOPENED}", f"staging {REOPENED}.json"]
# Faults of `mask_and_rescrub`, not of this test: a verified file is written before the two that go with it, and masking again
# passes it over, since it holds the word no more.
NO_ENTRY = "the log never says what the rows became, so a result taken out by hand counts again"
NOT_TOLD = "the correction that was open is refused, and the earlier version isn't kept"
FAULTS = {("off", 3): NO_ENTRY, ("off", 5): f"{NO_ENTRY}; {NOT_TOLD}", ("off", 6): NOT_TOLD, ("held", 7): NOT_TOLD}


@pytest.mark.parametrize("how, at", [
    pytest.param(how, at, id=f"{how}-{at}", marks=[pytest.mark.xfail(strict=True, raises=AssertionError, reason=FAULTS[how, at])] if (how, at) in FAULTS else [])
    for how in ("off", "held") for at in range(len(WRITES))])
def test_a_masking_cut_short_loses_nothing_and_is_finished_by_masking_again(papers, monkeypatch, tmp_path, how, at):
    root, kept = papers.data_root, tmp_path / "before"
    shutil.copytree(root, kept)
    with monkeypatch.context() as m:
        wrote = _stop(m, -1, how)
        _mask(papers)
    assert [LIST, *wrote[1:]] == WRITES
    whole = _files(papers)
    assert rowdrop.dropped(root, "pa", CHECKED) == {"lab_results": {0}}  # the result taken out by hand, now the first
    shutil.rmtree(root)
    shutil.copytree(kept, root)

    with monkeypatch.context() as m, pytest.raises(Off if how == "off" else PermissionError):
        _stop(m, at, how)
        _mask(papers)
    rebuild.run_rebuild(papers.ctx, papers.cfg)
    checked = json.loads(review_files.verified_path(root, "pa", CHECKED).read_text(encoding="utf-8"))
    out = rowdrop.dropped(root, "pa", CHECKED).get("lab_results", set())
    assert [checked["lab_results"][i]["analyte_raw"] for i in out] == ["TSH"]

    _mask(papers)
    assert _files(papers) == whole
    review_save.verify(root, "pb", REOPENED, {"cond-0-label": "History of [redacted] exposure"}, "desktop")
