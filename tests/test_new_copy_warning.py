"""A changed copy of a document already read is flagged, never merged or skipped (ING-9).

A re-saved file has new bytes, so a new doc_id. The scan marks a new file that stands where an older document no longer
is, and the review queue and the extract dry run say so. It is a warning only."""

import json

from conftest import confirm_settings
from test_extract import _doc_id, _fake, _unverify, efx, no_network  # noqa: F401  (fixtures)

from diagnoser import cli, extract, inventory, review
from diagnoser.fixtures import INVENTORY_CASES
from diagnoser.inventory import scan, write


def _scan(fx):
    rep = scan(fx.cfg)
    write(fx.cfg, rep.inventory)
    return rep


def _read(fx, profile: str, doc_id: str, *, verified: bool = True) -> None:
    """Mark a document as read: a verified file, or a staging file holding a record."""
    path = (review.verified_path if verified else review.staging_path)(fx.data_root, profile, doc_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"doc_id": doc_id, "record": {"doc_id": doc_id}}), encoding="utf-8")


def _resave(fx, key: str = "scan") -> None:
    """New bytes at the same path, as a re-download or re-scan makes."""
    fx.files[key].write_bytes(fx.files[key].read_bytes() + b"\n% saved again\n")


def _old_id(fx, key: str = "scan") -> str:
    token, rel, *_ = INVENTORY_CASES[key]
    return inventory.Inventory.load(fx.data_root / "private" / "inventory.json").lookup(token, rel).doc_id


def _only_new(rep, old_id: str) -> inventory.Entry:
    (new,) = [e for e in rep.inventory.entries.values() if not e.missing and e.new_copy_of]
    assert new.doc_id != old_id
    return new


def test_a_resaved_copy_of_a_verified_document_is_flagged_at_inventory(fx):
    _scan(fx)
    old = _old_id(fx)
    _read(fx, "pa", old)
    _resave(fx)
    rep = _scan(fx)
    new = _only_new(rep, old)
    assert new.new_copy_of == old and rep.inventory.entries[old].missing
    assert rep.new_copies == 1
    assert inventory.read_original(fx.data_root, new) == old
    # the note is kept in inventory.json, so a later scan keeps it
    again = _scan(fx)
    assert again.inventory.entries[new.doc_id].new_copy_of == old and again.new_copies == 1


def test_the_same_name_in_the_same_folder_with_another_extension_is_flagged(fx):
    _scan(fx)
    old = _old_id(fx)
    _read(fx, "pa", old, verified=False)  # staged counts too
    fx.files["scan"].unlink()
    resaved = fx.files["scan"].parent / "scanned referral.png"
    resaved.write_bytes(b"\x89PNG\r\n\x1a\n synthetic")
    rep = _scan(fx)
    assert _only_new(rep, old).new_copy_of == old


def test_an_unrelated_new_document_is_not_flagged(fx):
    _scan(fx)
    old = _old_id(fx)
    _read(fx, "pa", old)
    other = fx.files["digital"].parent / "A different document.pdf"
    other.write_bytes(fx.files["digital"].read_bytes() + b"\n% another\n")
    rep = _scan(fx)
    assert rep.new == 1 and rep.new_copies == 0
    assert not any(e.new_copy_of for e in rep.inventory.entries.values())
    assert not rep.inventory.entries[old].missing


def test_a_new_file_beside_one_that_is_still_there_is_not_flagged(fx):
    _scan(fx)
    twin = fx.files["scan"].with_suffix(".png")  # same name, but the older file is still found
    twin.write_bytes(b"\x89PNG\r\n\x1a\n synthetic twin")
    rep = _scan(fx)
    assert rep.new == 1 and not any(e.new_copy_of for e in rep.inventory.entries.values())


def test_a_replaced_file_is_noted_but_not_counted_while_the_old_one_was_never_read(fx):
    _scan(fx)
    _resave(fx)
    rep = _scan(fx)
    assert any(e.new_copy_of for e in rep.inventory.entries.values())
    assert rep.new_copies == 0  # nothing was paid for the old one, so there is nothing to warn about


def test_the_review_queue_says_which_document_it_looks_like(fx):
    _scan(fx)
    old = _old_id(fx)
    _read(fx, "pa", old)
    _resave(fx)
    new = _only_new(_scan(fx), old)
    _read(fx, "pa", new.doc_id, verified=False)
    rec = {"source_kind": "scan", "doc_type": "referral", "doc_date": "2026-01-02", "pages": 1}
    path = review.staging_path(fx.data_root, "pa", new.doc_id)
    path.write_text(json.dumps({"doc_id": new.doc_id, "profile": "pa", "status": "staged", "record": rec, "checks": []}), encoding="utf-8")
    (item,) = [i for i in review.queue_items(fx.data_root) if i["doc_id"] == new.doc_id]
    assert item["possible_duplicate"] is True and item["new_copy_of"] == old


def test_the_dry_run_counts_new_copies_without_skipping_them(fx):
    _scan(fx)
    old = _old_id(fx)
    _read(fx, "pa", old)
    _resave(fx)
    new = _only_new(_scan(fx), old)
    dr = extract.dry_run(fx.cfg, "fake", [new.doc_id])
    assert dr.new_copies == 1 and dr.skipped == {} and dr.documents == 1
    lines = extract.dry_run_lines(dr)
    assert any("look like new copies of documents already read" in ln for ln in lines)
    assert f"    {new.doc_id} looks like a new copy of {old}" in lines  # the ids, so the owner can leave one out
    assert "scanned referral" not in "\n".join(lines).lower()  # never a file name
    assert not any("look like new copies" in ln for ln in extract.dry_run_lines(extract.DryRun(documents=1, pages=1)))


def test_the_command_prints_the_count_and_nothing_that_names_a_file(fx, run):
    code, out, err = run(fx.ctx, "inventory")
    assert code == 0, err
    assert "look like new copies" not in out
    old = _old_id(fx)
    _read(fx, "pa", old)
    _resave(fx)
    code, out, err = run(fx.ctx, "inventory")
    assert code == 0, err
    assert "1 new file(s) look like new copies of documents already read; `extract --dry-run` lists them" in out
    low = (out + err).lower()
    assert "scanned referral" not in low and old not in low
    for s in fx.planted:
        assert s.lower() not in low


def test_a_long_list_of_new_copies_is_capped_with_a_count_of_the_rest():
    ids = [(f"{i:016x}", f"{i + 1000:016x}") for i in range(extract.NEW_COPY_LIST_CAP + 5)]
    lines = extract.new_copy_lines(extract.DryRun(new_copy_ids=ids))
    assert sum("looks like a new copy of" in ln for ln in lines) == extract.NEW_COPY_LIST_CAP
    assert lines[-1] == "    +5 more" and extract.new_copy_lines(extract.DryRun()) == []


def _flag_digital_as_new_copy_of_letterhead(efx) -> tuple[str, str]:
    _unverify(efx)
    new, old = _doc_id(efx, "digital"), _doc_id(efx, "letterhead")
    _read(efx, "pa", old)
    inv = inventory.Inventory.load(efx.data_root / "private" / "inventory.json")
    inv.entries[new].new_copy_of = old
    write(efx.cfg, inv)
    return new, old


def test_a_small_real_run_prints_the_warning_beside_the_page_count(efx, run, monkeypatch):
    confirm_settings(efx)
    new, old = _flag_digital_as_new_copy_of_letterhead(efx)
    fake = _fake(efx)
    monkeypatch.setattr(cli, "make_transcriber", lambda: fake)
    code, out, err = run(efx.ctx, "extract", new)  # one page: under the ceiling, no --yes needed
    assert code == 0, err
    lines = out.splitlines()
    assert any(ln.startswith("Sending 1 page(s)") for ln in lines)
    assert "  1 of these look like new copies of documents already read (a re-saved or re-downloaded file). " \
        "Nothing is skipped; to leave them out, cancel (Ctrl+C) and name the doc_ids you do want next time." in lines
    assert f"    {new} looks like a new copy of {old}" in lines
    assert "Staged 1 document(s)" in out  # warned, not skipped


def test_the_wording_fits_the_run_it_is_printed_in():
    one = [("a" * 16, "b" * 16)]
    dry = extract.new_copy_lines(extract.DryRun(pages=3, new_copy_ids=one))[0]
    assert "1 of these look like" in dry and dry.endswith("name the doc_ids you do want.") and "Ctrl+C" not in dry
    real = extract.new_copy_lines(extract.DryRun(pages=3, new_copy_ids=one), dry=False)[0]
    assert "1 of these look like" in real and real.endswith("cancel (Ctrl+C) and name the doc_ids you do want next time.")
    local = extract.new_copy_lines(extract.DryRun(pages=0, local=1, new_copy_ids=one), dry=False)[0]
    assert "1 in this run look like" in local and "of these" not in local  # no "Sending" line to point back to
