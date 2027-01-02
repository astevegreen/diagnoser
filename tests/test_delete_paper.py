"""Delete Diagnoser's copy of a paper for good (delete_paper.py). Synthetic papers only."""

import dataclasses
import json
import sqlite3

import pytest

from diagnoser import (
    delete_paper, extract, inventory, not_mine, rebuild, review_files, review_queue, review_save, sending,
    setup_papers, setup_waiting,
)
from diagnoser.errors import UserError
from diagnoser.serve import sent
from test_not_mine import _files, _rows, paper, two_parts  # noqa: F401 - fixtures
from test_review import POST, _client, _form, rfx  # noqa: F401 - a fixture
from test_sending import home  # noqa: F401 - a fixture

VALUE = "Creatinine"  # printed on the paper, so it is in every copy of what was read


def _kept(fx, doc=None):
    """Every file the app has of the paper, whoever's and whatever its ending."""
    return sorted(p for d in ("staging", "verified") for p in (fx.data_root / d).rglob(f"{doc or fx.doc}*"))


def _marker(fx, who="pa", doc=None):
    return json.loads(review_files.staging_path(fx.data_root, who, doc or fx.doc).read_text(encoding="utf-8"))


def test_every_copy_goes_and_the_original_stays(paper):  # noqa: F811
    root, doc = paper.data_root, paper.doc
    log = {p: p.read_bytes() for p in (root / "events").rglob("*.jsonl")}
    not_mine.take_out(root, "pa", doc, "desktop", to="pb")
    not_mine.take_out(root, "pb", doc, "desktop")  # its copies are two deep now
    review_files.staging_path(root, "pa", doc).with_suffix(".md").write_text(VALUE, encoding="utf-8")
    (root / "verified" / "pa" / f"{doc} (1).json").write_text(json.dumps({"x": VALUE}), encoding="utf-8")  # Google Drive's own copy
    assert any(VALUE in p.read_text(encoding="utf-8") for p in _files(paper))
    assert delete_paper.delete(root, "pb", doc, "desktop", now="2026-12-30T12:00:00Z") == 1
    assert _kept(paper) == [review_files.staging_path(root, "pb", doc)]
    assert _marker(paper, "pb") == {"doc_id": doc, "profile": "pb", "status": "skipped", "record": {},
                                    "deleted_at": "2026-12-30T12:00:00Z", "deleted_machine": "desktop"}
    assert paper.files["letterhead"].read_bytes() == paper.raw
    assert all(p.read_bytes().startswith(was) for p, was in log.items())  # the log is only added to
    assert _rows(paper) == _rows(paper, "pb") == {"documents": 0, "lab_results": 0}


def test_its_file_is_never_offered_again_and_nothing_brings_it_back(paper):  # noqa: F811
    root, doc = paper.data_root, paper.doc
    not_mine.take_out(root, "pa", doc, "desktop")
    delete_paper.delete(root, "pa", doc, "desktop")
    inventory.write(paper.cfg, inventory.scan(paper.cfg).inventory)  # another look in the folder
    inv = inventory.Inventory.load(root / "private" / "inventory.json")
    assert doc in inv.entries and not inv.entries[doc].missing
    assert doc not in setup_papers.select_extract_candidates(paper.cfg, batch_limit=99)[0]
    for staged in (False, True):
        assert doc not in {e.doc_id for e in setup_waiting.unread_documents(root, inv, staged=staged)}
    batch = extract.dry_run(paper.cfg, "a-model", [doc])
    assert batch.pages == 0
    assert ("pa", doc) not in review_queue.queue(root) and review_save.dismissed_items(root) == [] and review_queue.progress_counts(root)["skipped"] == 0
    for undo in (lambda: review_save.restore(root, "pa", doc, "desktop"), lambda: not_mine.take_out(root, "pa", doc, "desktop", to="pb"),
                 lambda: delete_paper.delete(root, "pa", doc, "desktop")):
        with pytest.raises(UserError, match="deleted for good"):
            undo()
    with pytest.raises(UserError):
        not_mine.put_back(root, "pa", doc, "desktop")
    assert _kept(paper) == [review_files.staging_path(root, "pa", doc)]


def test_a_new_version_of_a_deleted_paper_isnt_called_a_copy_of_one_already_read(paper):  # noqa: F811
    root, doc = paper.data_root, paper.doc
    entry = inventory.Inventory.load(root / "private" / "inventory.json").entries[doc]
    newer = dataclasses.replace(entry, doc_id="00000000000000cc", new_copy_of=doc)
    assert inventory.read_original(root, newer) == doc
    not_mine.take_out(root, "pa", doc, "desktop")
    delete_paper.delete(root, "pa", doc, "desktop")
    assert inventory.read_original(root, newer) is None


def test_only_a_paper_that_is_out_of_the_records_can_go(paper):  # noqa: F811
    root, doc = paper.data_root, paper.doc
    was = _files(paper)
    with pytest.raises(UserError, match="still in .*Take it out there first"):
        delete_paper.delete(root, "pa", doc, "desktop")
    assert _files(paper) == was
    not_mine.take_out(root, "pa", doc, "desktop", to="pb")  # it waits on Review there
    was = _files(paper)
    for who in ("pa", "pb"):
        with pytest.raises(UserError, match="Take it out there first"):
            delete_paper.delete(root, who, doc, "desktop")
    assert _files(paper) == was


def test_a_file_that_cant_be_read_stops_it(paper):  # noqa: F811
    root, doc = paper.data_root, paper.doc
    not_mine.take_out(root, "pa", doc, "desktop")
    bad = review_files.verified_path(root, "pb", doc)
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text('{"half', encoding="utf-8")
    was = {p: p.read_bytes() for p in _kept(paper)}
    with pytest.raises(UserError, match="can't be read"):
        delete_paper.delete(root, "pa", doc, "desktop")
    assert {p: p.read_bytes() for p in _kept(paper)} == was


def test_a_text_goes_with_all_its_parts_or_not_at_all(two_parts, monkeypatch):  # noqa: F811
    root, unread = two_parts.data_root, "00000000000000bb"
    monkeypatch.setattr(not_mine, "together", lambda root, d: [d, *(x for x in (two_parts.doc, two_parts.other, unread) if x != d)])
    not_mine.take_out(root, "pa", two_parts.doc, "desktop")
    path = review_files.staging_path(root, "pa", two_parts.other)
    out = path.read_text(encoding="utf-8")
    path.write_text(json.dumps(json.loads(out) | {"status": "staged"}), encoding="utf-8")
    was = {p: p.read_bytes() for p in _kept(two_parts)}
    with pytest.raises(UserError, match="another part of this text"):
        delete_paper.delete(root, "pa", two_parts.doc, "desktop")
    assert {p: p.read_bytes() for p in _kept(two_parts)} == was
    path.write_text(out, encoding="utf-8")
    assert delete_paper.delete(root, "pa", two_parts.doc, "desktop") == 3
    assert all(inventory.is_deleted(root, d) for d in (two_parts.doc, two_parts.other, unread))  # nor is the one nobody had read offered


def test_a_part_that_was_deleted_doesnt_hold_up_the_others(paper, monkeypatch):  # noqa: F811
    """A chat that grew after its first part was deleted: the new part is a paper like any other."""
    root, old = paper.data_root, "00000000000000aa"
    review_files.staging_path(root, "pa", old).write_text(json.dumps({"status": "skipped", "record": {}, inventory.DELETED: "2026-12-30T12:00:00Z"}), encoding="utf-8")
    entry = inventory.Inventory.load(root / "private" / "inventory.json").entries[paper.doc]
    monkeypatch.setattr(inventory.Inventory, "parts_of", lambda self, d: [entry, dataclasses.replace(entry, doc_id=old)])
    assert not_mine.together(root, paper.doc) == [paper.doc]
    not_mine.take_out(root, "pa", paper.doc, "desktop")
    not_mine.put_back(root, "pa", paper.doc, "desktop")
    assert not_mine.holder(root, paper.doc) == "pa"


def test_one_cut_short_is_still_listed_and_can_be_finished(paper, monkeypatch):  # noqa: F811
    root, doc = paper.data_root, paper.doc
    not_mine.take_out(root, "pa", doc, "desktop")
    extra = review_files.staging_path(root, "pb", doc)
    extra.parent.mkdir(parents=True, exist_ok=True)
    extra.write_text(json.dumps({"transcripts": {"1": VALUE}}), encoding="utf-8")  # a paid reply under somebody else
    with monkeypatch.context() as m:
        m.setattr(delete_paper, "atomic_write_text", lambda *a: (_ for _ in ()).throw(PermissionError(13, "held")))
        r = _client(paper).post(f"/review/pa/{doc}/delete", data={"sure": "1"}, headers=POST)
    assert r.status_code == 422 and "Try again" in r.text
    assert [d["doc_id"] for d in review_save.dismissed_items(root)] == [doc]
    delete_paper.delete(root, "pa", doc, "desktop")
    assert _kept(paper) == [review_files.staging_path(root, "pa", doc)] and inventory.is_deleted(root, doc)


@pytest.mark.asks_author
@pytest.mark.parametrize("before", [False, True])
def test_a_paper_deleted_while_it_is_being_read_keeps_nothing(home, before):  # noqa: F811
    """Another part of its text was deleted, which marks this one too, while it was with the AI reader."""
    root, doc = home.root, home.note
    sending.set_authors(root, {doc: "provider"})
    answer = home.fake.transcribe
    marker = review_files.staging_path(root, "pb" if before else "pa", doc)  # it may be under somebody else

    def meanwhile(request):
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({"doc_id": doc, "profile": marker.parent.name, "status": "skipped", "record": {}, inventory.DELETED: "2026-12-30T12:00:00Z"}), encoding="utf-8")
        return answer(request)

    home.fake.transcribe = meanwhile
    rep = home.run(doc)
    assert (rep.staged, rep.skipped) == (0, {sending.DELETED_MEANWHILE: 1})
    assert [p for d in ("staging", "verified") for p in (root / d).rglob(f"{doc}*")] == [marker]
    assert inventory.is_deleted(root, doc) and "transcripts" not in json.loads(marker.read_text(encoding="utf-8"))


@pytest.mark.parametrize("holds", ["verified", "not_mine", "transcripts", "record", "somebody else"])
def test_a_marker_that_holds_a_paper_again_can_be_reached(paper, holds):  # noqa: F811
    """Two computers at once: one deleted the paper, and the other's save of it came through as well."""
    root, doc = paper.data_root, paper.doc
    checked = review_files.verified_path(root, "pa", doc).read_bytes()
    not_mine.take_out(root, "pa", doc, "desktop")
    out = _marker(paper)
    delete_paper.delete(root, "pa", doc, "desktop")
    if holds == "verified":
        review_files.verified_path(root, "pa", doc).write_bytes(checked)
        assert not inventory.is_deleted(root, doc)
        not_mine.take_out(root, "pa", doc, "desktop")
    elif holds == "somebody else":
        other = review_files.staging_path(root, "pb", doc)
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_text(json.dumps(out | {"profile": "pb"}), encoding="utf-8")
    else:
        more = {holds: out[holds] if holds in out else {"1": {"reply": VALUE}}}
        review_files.staging_path(root, "pa", doc).write_text(json.dumps(_marker(paper) | more), encoding="utf-8")
    assert not inventory.is_deleted(root, doc) and [d["doc_id"] for d in review_save.dismissed_items(root)] == [doc]
    delete_paper.delete(root, "pa", doc, "desktop")
    assert inventory.is_deleted(root, doc) and not any(VALUE in p.read_text(encoding="utf-8") for p in _kept(paper))


def test_a_new_part_can_be_given_when_an_older_one_was_deleted(paper, monkeypatch):  # noqa: F811
    root, new = paper.data_root, "00000000000000bb"
    not_mine.take_out(root, "pa", paper.doc, "desktop")
    delete_paper.delete(root, "pa", paper.doc, "desktop")
    path = root / "private" / "inventory.json"
    inv = inventory.Inventory.load(path)
    inv.entries[new] = dataclasses.replace(inv.entries[paper.doc], doc_id=new, profile=None)
    path.write_text(inv.to_json(), encoding="utf-8")
    monkeypatch.setattr(inventory.Inventory, "parts_of", lambda self, d: [self.entries[paper.doc], self.entries[new]])
    assert not_mine.give(root, {new: "pb"}, "desktop").refused == ()
    assert inventory.Inventory.load(path).entries[new].profile == "pb"
    monkeypatch.undo()
    assert not_mine.give(root, {paper.doc: "pb"}, "desktop").refused == ("this paper was deleted for good",)


def test_what_was_sent_has_no_link_to_a_deleted_paper(paper):  # noqa: F811
    root, doc = paper.data_root, paper.doc
    inv = inventory.Inventory.load(root / "private" / "inventory.json")
    not_mine.take_out(root, "pa", doc, "desktop")
    assert sent._paper(root, inv, {}, {}, doc, "pa").href == "/review"
    delete_paper.delete(root, "pa", doc, "desktop")
    assert sent._paper(root, inv, {}, {}, doc, "pa").href == ""


def test_an_old_dismissal_can_still_be_reached(paper):  # noqa: F811
    root = paper.data_root
    for i in range(30):
        review_files.staging_path(root, "pa", f"{i:016x}").write_text(json.dumps({"status": "skipped", "record": {"doc_type": "other"}}), encoding="utf-8")
    assert len(review_save.dismissed_items(root)) == 30


def test_the_page_names_what_anybody_entered_from_it(paper, monkeypatch):  # noqa: F811
    root, doc = paper.data_root, paper.doc
    not_mine.take_out(root, "pa", doc, "desktop", to="pb")
    not_mine.take_out(root, "pb", doc, "desktop")
    monkeypatch.setattr(not_mine, "entered_from", lambda root, who, docs: not_mine.Entered(("Examplestatin",), ("Sore knee",)) if who == "pa" else not_mine.Entered())
    said = _client(paper).get(f"/review/pb/{doc}/delete").text
    name = not_mine.household(root)["pa"]
    assert f"Examplestatin on {name}" in said and "Sore knee" in said


def test_the_page_says_what_stays_and_asks_first(paper):  # noqa: F811
    root, doc, page = paper.data_root, paper.doc, _client(paper)
    url = f"/review/pa/{doc}/delete"
    assert page.get(url).status_code == 422  # it is in the records
    not_mine.take_out(root, "pa", doc, "desktop")
    assert url in page.get("/review").text
    said = page.get(url).text
    for words in ("original file", "Briefs you saved", "Possibilities", "health-record file", "log", "backups", "can't be undone"):
        assert words in said
    was = _files(paper)
    r = page.post(url, headers=POST)
    assert r.status_code == 422 and "tick the box" in r.text and _files(paper) == was
    r = page.post(url, data={"sure": "1"}, headers=POST)
    assert r.headers["location"] == "/review?msg=deleted_for_good"
    after = page.get(r.headers["location"]).text
    assert "Deleted for good" in after and url not in after
    assert "deleted for good" in page.get(url).text


def test_the_database_forgets_it_at_once(paper):  # noqa: F811
    root, doc = paper.data_root, paper.doc
    not_mine.take_out(root, "pa", doc, "desktop")
    delete_paper.delete(root, "pa", doc, "desktop")
    rebuild.run_rebuild(paper.ctx, paper.cfg)
    conn = sqlite3.connect(paper.ctx.cache_db)
    try:
        assert conn.execute("SELECT profile_id, status, doc_type, doc_date FROM documents WHERE doc_id = ?", (doc,)).fetchall() == [(None, "skipped", None, None)]
    finally:
        conn.close()
