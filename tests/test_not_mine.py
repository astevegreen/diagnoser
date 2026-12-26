""" "This paper isn't mine": out of every list with all that was read from it, and back as it was. Synthetic papers only."""

import json
import sqlite3

import pytest

from diagnoser import inventory, not_mine, review
from diagnoser.errors import UserError
from diagnoser.rebuild import build
from test_review import POST, _client, _form, _id, rfx  # noqa: F401 - the fixture


@pytest.fixture
def paper(rfx):  # noqa: F811
    """A checked paper of the first person, and its file as it was before anything here."""
    doc = _id(rfx, "letterhead")
    review.verify(rfx.data_root, "pa", doc, _form(review.screen(rfx.data_root, "pa", doc)), "desktop")
    rfx.doc, rfx.raw = doc, rfx.files["letterhead"].read_bytes()
    return rfx


def _rows(fx, profile="pa"):
    conn = sqlite3.connect(":memory:")
    try:
        build(conn, fx.data_root)
        return {t: conn.execute(f"SELECT COUNT(*) FROM {t} WHERE doc_id = ? AND doc_id IN "
                                "(SELECT doc_id FROM documents JOIN profiles USING (profile_id) WHERE token = ?)", (fx.doc, profile)).fetchone()[0] for t in ("documents", "lab_results")}
    finally:
        conn.close()


def _files(fx):
    return {p: json.loads(p.read_text(encoding="utf-8")) for d in ("verified", "staging") for p in (fx.data_root / d).rglob(f"{fx.doc}.json")}


def test_a_checked_paper_leaves_with_everything_from_it_and_comes_back_as_it_was(paper):
    before, files = _rows(paper), _files(paper)
    assert before["lab_results"] > 0
    page, url = _client(paper), f"/review/pa/{paper.doc}/not-mine"
    assert "original file" in page.get(url).text
    r = page.post(url, data={"to": ""}, headers=POST)
    assert r.headers["location"] == f"/review?msg=not_mine&undo=pa/{paper.doc}"
    assert _rows(paper) == {"documents": 0, "lab_results": 0}  # what every list, chart, brief and AI helper reads from
    assert not review.verified_path(paper.data_root, "pa", paper.doc).exists() and ("pa", paper.doc) not in review.queue(paper.data_root)
    assert paper.files["letterhead"].read_bytes() == paper.raw
    assert "Undo" in page.get(r.headers["location"]).text
    page.post(f"/review/pa/{paper.doc}/restore", headers=POST)
    assert _rows(paper) == before and _files(paper) == files
    with pytest.raises(UserError, match="already back"):
        not_mine.put_back(paper.data_root, "pa", paper.doc, "desktop")


def test_filed_under_the_other_person_it_waits_for_their_check(paper):
    files = _files(paper)
    not_mine.take_out(paper.data_root, "pa", paper.doc, "desktop", to="pb")
    assert _rows(paper) == {"documents": 0, "lab_results": 0} and _rows(paper, "pb") == {"documents": 1, "lab_results": 0}
    assert ("pb", paper.doc) in review.queue(paper.data_root)
    entry = inventory.Inventory.load(paper.data_root / "private" / "inventory.json").entries[paper.doc]
    assert entry.profile == "pb"
    not_mine.put_back(paper.data_root, "pa", paper.doc, "desktop")
    assert _files(paper) == files


def test_once_they_checked_it_the_undo_is_theirs(paper):
    not_mine.take_out(paper.data_root, "pa", paper.doc, "desktop", to="pb")
    review.verify(paper.data_root, "pb", paper.doc, _form(review.screen(paper.data_root, "pb", paper.doc)), "desktop")
    assert _rows(paper, "pb")["lab_results"] > 0 and _rows(paper)["documents"] == 0
    with pytest.raises(UserError, match="has checked this paper since"):
        not_mine.put_back(paper.data_root, "pa", paper.doc, "desktop")


def test_a_paper_not_checked_yet_keeps_its_draft_through_it(rfx):  # noqa: F811
    doc = _id(rfx, "letterhead")
    form = _form(review.screen(rfx.data_root, "pa", doc), **{"lab-0-value_raw": "31"})
    review.save_draft(rfx.data_root, "pa", doc, form)
    not_mine.take_out(rfx.data_root, "pa", doc, "desktop")
    assert ("pa", doc) not in review.queue(rfx.data_root)
    not_mine.put_back(rfx.data_root, "pa", doc, "desktop")
    assert review.screen(rfx.data_root, "pa", doc)["labs"][0]["values"]["value_raw"] == "31"


def test_what_cant_be_taken_out_says_why(paper):
    with pytest.raises(UserError, match="pick somebody else"):
        not_mine.take_out(paper.data_root, "pa", paper.doc, "desktop", to="pa")
    with pytest.raises(UserError, match="isn't in these records"):
        not_mine.take_out(paper.data_root, "pb", paper.doc, "desktop")
    path = review.verified_path(paper.data_root, "pa", paper.doc)
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | {"source_kind": "fhir"}), encoding="utf-8")
    with pytest.raises(UserError, match="health-record file"):
        not_mine.take_out(paper.data_root, "pa", paper.doc, "desktop")


def test_the_page_is_reached_from_a_checked_paper(paper):
    rows = _client(paper).get(f"/review/pa/{paper.doc}/rows")
    assert rows.status_code == 200 and f"/review/pa/{paper.doc}/not-mine" in rows.text
