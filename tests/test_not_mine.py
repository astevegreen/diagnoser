""" "This paper isn't mine": out of every list with all that was read from it, and back as it was. Synthetic papers only."""

import dataclasses
import json
import pathlib
import sqlite3
import threading
import time

import pytest

from diagnoser import (
    brief, date_order, date_settle, evidence, inventory, not_mine, paper_medicines, rebuild, review_files,
    review_form, review_mask, review_queue, review_save, review_screen,
)
from diagnoser.errors import UserError
from diagnoser.rebuild import build
from test_auto_read_lifecycle import _auto_pair
from test_review import POST, _client, _form, _id, rfx  # noqa: F401 - the fixture


@pytest.fixture
def paper(rfx):  # noqa: F811
    """A checked paper of the first person, and its file as it was before anything here."""
    doc = _id(rfx, "letterhead")
    review_save.verify(rfx.data_root, "pa", doc, _form(review_screen.screen(rfx.data_root, "pa", doc)), "desktop")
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
    assert not review_files.verified_path(paper.data_root, "pa", paper.doc).exists() and ("pa", paper.doc) not in review_queue.queue(paper.data_root)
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
    assert ("pb", paper.doc) in review_queue.queue(paper.data_root)
    entry = inventory.Inventory.load(paper.data_root / "private" / "inventory.json").entries[paper.doc]
    assert entry.profile == "pb"
    not_mine.put_back(paper.data_root, "pa", paper.doc, "desktop")
    assert _files(paper) == files


def test_once_they_checked_it_the_undo_is_theirs(paper):
    not_mine.take_out(paper.data_root, "pa", paper.doc, "desktop", to="pb")
    review_save.verify(paper.data_root, "pb", paper.doc, _form(review_screen.screen(paper.data_root, "pb", paper.doc)), "desktop")
    assert _rows(paper, "pb")["lab_results"] > 0 and _rows(paper)["documents"] == 0
    with pytest.raises(UserError, match="has checked this paper since"):
        not_mine.put_back(paper.data_root, "pa", paper.doc, "desktop")


def test_a_paper_not_checked_yet_keeps_its_draft_through_it(rfx):  # noqa: F811
    doc = _id(rfx, "letterhead")
    form = _form(review_screen.screen(rfx.data_root, "pa", doc), **{"lab-0-value_raw": "31"})
    review_form.save_draft(rfx.data_root, "pa", doc, form)
    not_mine.take_out(rfx.data_root, "pa", doc, "desktop")
    assert ("pa", doc) not in review_queue.queue(rfx.data_root)
    not_mine.put_back(rfx.data_root, "pa", doc, "desktop")
    assert review_screen.screen(rfx.data_root, "pa", doc)["labs"][0]["values"]["value_raw"] == "31"


def test_what_cant_be_taken_out_says_why(paper):
    with pytest.raises(UserError, match="pick somebody else"):
        not_mine.take_out(paper.data_root, "pa", paper.doc, "desktop", to="pa")
    with pytest.raises(UserError, match="isn't in these records"):
        not_mine.take_out(paper.data_root, "pb", paper.doc, "desktop")
    path = review_files.verified_path(paper.data_root, "pa", paper.doc)
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | {"source_kind": "fhir"}), encoding="utf-8")
    with pytest.raises(UserError, match="health-record file"):
        not_mine.take_out(paper.data_root, "pa", paper.doc, "desktop")


def test_the_page_is_reached_from_a_checked_paper(paper):
    rows = _client(paper).get(f"/review/pa/{paper.doc}/rows")
    assert rows.status_code == 200 and f"/review/pa/{paper.doc}/not-mine" in rows.text


def _bytes(fx):
    return {p: p.read_bytes() for d in ("verified", "staging") for p in (fx.data_root / d).rglob(f"{fx.doc}.json")}


def test_another_computers_older_database_is_refused_until_its_update(paper):
    """The paper was taken out on the other computer, and the files came here: this database still counts it."""
    root = paper.data_root
    rebuild.run_rebuild(paper.ctx, paper.cfg)

    def current(profile="pa"):
        conn = sqlite3.connect(paper.ctx.cache_db)
        try:
            pid = conn.execute("SELECT profile_id FROM profiles WHERE token = ?", (profile,)).fetchone()[0]
            evidence.check_current(conn, root, pid, profile)
        finally:
            conn.close()

    for change in (lambda: not_mine.take_out(root, "pa", paper.doc, "laptop"), lambda: not_mine.put_back(root, "pa", paper.doc, "laptop")):
        current()
        change()
        with pytest.raises(UserError, match="latest entries"):
            current()
        with pytest.raises(UserError, match="rebuild"):
            brief.current(root, paper.ctx.cache_db, "pa")
        rebuild.run_rebuild(paper.ctx, paper.cfg)
    current()


class Crash(BaseException):
    """The computer went off: nothing after it runs, no clearing up either."""


def test_a_move_cut_short_leaves_the_paper_with_one_person_and_can_be_finished(paper, monkeypatch):
    root, doc = paper.data_root, paper.doc
    files, real = _bytes(paper), pathlib.Path.unlink

    def off(self, *a, **k):
        if self.name == f"{doc}.json":
            raise Crash
        return real(self, *a, **k)

    with monkeypatch.context() as m:
        m.setattr(pathlib.Path, "unlink", off)
        with pytest.raises(Crash):
            not_mine.take_out(root, "pa", doc, "desktop", to="pb")
    assert review_files.staging_path(root, "pb", doc).exists() and review_files.verified_path(root, "pa", doc).exists()
    assert not_mine.holder(root, doc) == "pa" and ("pb", doc) not in review_queue.queue(root)
    assert _rows(paper)["lab_results"] > 0 and _rows(paper, "pb") == {"documents": 0, "lab_results": 0}
    with pytest.raises(UserError, match="still in .*'s records.*This paper isn't mine"):
        review_save.verify(root, "pb", doc, _form(review_screen.screen(root, "pb", doc)), "desktop")
    not_mine.take_out(root, "pa", doc, "desktop", to="pb")  # the same press again
    assert not_mine.holder(root, doc) == "pb" and not (review_files.verified_path(root, "pa", doc).exists() or review_files.staging_path(root, "pa", doc).exists())
    not_mine.put_back(root, "pa", doc, "desktop")
    assert _bytes(paper) == files


def test_a_paper_dismissed_after_a_move_that_was_cut_short_turns_up_nowhere(paper, monkeypatch):
    root, doc = paper.data_root, paper.doc
    review_files.verified_path(root, "pa", doc).unlink()  # it waits on Review
    with monkeypatch.context() as m:
        m.setattr(not_mine._Steps, "event", lambda *a: (_ for _ in ()).throw(Crash))
        with pytest.raises(Crash):
            not_mine.take_out(root, "pa", doc, "desktop", to="pb")
    assert review_files.staging_path(root, "pb", doc).exists() and not_mine.holder(root, doc) == "pa"
    data = json.loads(review_files.staging_path(root, "pa", doc).read_text(encoding="utf-8")) | {"status": "staged"}
    review_files.staging_path(root, "pa", doc).write_text(json.dumps(data), encoding="utf-8")
    review_save.dismiss(root, "pa", doc, "desktop")
    assert not_mine.holder(root, doc) == "" and doc not in [d for _, d in review_queue.queue(root)]


def test_a_paper_checked_for_two_people_on_two_computers_is_settled_on_inventory(paper):
    root, doc = paper.data_root, paper.doc
    path = review_files.verified_path(root, "pb", doc)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(review_files.verified_path(root, "pa", doc).read_bytes())
    with pytest.raises(UserError, match="checked for two people. On Inventory"):
        _rows(paper)
    r = _client(paper).post("/inventory/move", data={"pick": [doc], "to": "pb"}, headers=POST)
    assert "msg=papers_" in r.headers["location"]
    assert not_mine.holder(root, doc) == "pb" and _rows(paper)["lab_results"] == 0 and _rows(paper, "pb")["lab_results"] > 0


def test_an_open_correction_comes_back_with_what_was_typed(paper):
    root, doc = paper.data_root, paper.doc
    review_save.reopen(root, "pa", doc, "desktop")
    review_form.save_draft(root, "pa", doc, _form(review_screen.screen(root, "pa", doc), **{"lab-0-value_raw": "31"}))
    files = _bytes(paper)
    for to in ("", "pb"):
        not_mine.take_out(root, "pa", doc, "desktop", to=to)
        not_mine.put_back(root, "pa", doc, "desktop")
        assert _bytes(paper) == files
    assert review_screen.screen(root, "pa", doc)["labs"][0]["values"]["value_raw"] == "31"


def test_dates_turned_for_the_other_person_never_get_into_the_checked_version(paper):
    root, doc = paper.data_root, paper.doc
    vp, sp = review_files.verified_path(root, "pa", doc), review_files.staging_path(root, "pa", doc)
    v, s = (json.loads(p.read_text(encoding="utf-8")) for p in (vp, sp))
    for rec in (v, s["record"]):  # printed 05/03/2025, month first by the setting of the first person
        rec["doc_date"] = "2025-05-03"
        for row in rec["lab_results"]:
            row["collected_at"] = "2025-05-03"
    v |= {"date_order": date_order.MONTH_FIRST, "date_order_basis": date_order.SETTING}
    s |= {"date_order": {"proof": [], "ruled_out": [], "numeric": True, "either": True, "order": date_order.MONTH_FIRST, "basis": date_order.SETTING, "hold": False},
          "date_reads": [{"table": "record", "i": None, "field": "doc_date", "printed": "05/03/2025", "iso": "2025-05-03"}] + [
              {"table": "lab_results", "i": i, "field": "collected_at", "printed": "05/03/2025", "iso": "2025-05-03"} for i in range(len(v["lab_results"]))]}
    vp.write_text(not_mine._dump(v), encoding="utf-8", newline="\n")
    sp.write_text(not_mine._dump(s), encoding="utf-8", newline="\n")
    files = _bytes(paper)
    not_mine.take_out(root, "pa", doc, "desktop", to="pb")
    people = root / "private" / "profiles.toml"
    text = people.read_text(encoding="utf-8")
    people.write_text(text.replace("[profiles.pb]", f'[profiles.pb]\ndate_order = "{date_order.DAY_FIRST}"'), encoding="utf-8")
    date_settle.rework(root, "pb", None)
    assert json.loads(review_files.staging_path(root, "pb", doc).read_text(encoding="utf-8"))["record"]["doc_date"] == "2025-03-05"
    not_mine.put_back(root, "pa", doc, "desktop")
    assert _bytes(paper) == files


def test_a_paper_goes_back_through_a_second_person_who_never_checked_it(paper):
    root, doc = paper.data_root, paper.doc
    files = _bytes(paper)
    not_mine.take_out(root, "pa", doc, "desktop", to="pb")
    not_mine.take_out(root, "pb", doc, "desktop")  # it isn't theirs either
    assert not_mine.holder(root, doc) == "" and not_mine.about(root, "pb", doc)["came_from"] == ["pa"]
    assert not_mine.take_out(root, "pb", doc, "desktop", to="pa") == []
    assert _bytes(paper) == files


def test_a_name_listed_while_the_paper_was_away_is_masked_when_it_comes_back(paper):
    root, doc = paper.data_root, paper.doc
    vp = review_files.verified_path(root, "pa", doc)
    rec = json.loads(vp.read_text(encoding="utf-8")) | {"clinician": "Dr Quennell Osterby"}
    vp.write_text(not_mine._dump(rec), encoding="utf-8")
    not_mine.take_out(root, "pa", doc, "desktop", to="pb")
    review_mask.mask_and_rescrub(root, "pa", "Quennell Osterby", "names", "desktop")
    not_mine.put_back(root, "pa", doc, "desktop")
    assert not any(b"Quennell" in raw for raw in _bytes(paper).values())
    assert not vp.exists() and ("pa", doc) in review_queue.queue(root)  # nobody has checked it as it is now


def test_the_pages_say_what_stays_and_how_to_undo_a_move(paper):
    page = _client(paper)
    text = page.get(f"/review/pa/{paper.doc}/not-mine").text
    assert "To undo that later, open the paper under the other person and choose This paper isn't mine." in text
    r = page.post(f"/review/pa/{paper.doc}/not-mine", data={"to": "pb"}, headers=POST)
    assert "stays on the first person" in page.get(r.headers["location"]).text
    assert "Put it back there, as it was before." in page.get(f"/review/pb/{paper.doc}/not-mine").text
    review_save.verify(paper.data_root, "pb", paper.doc, _form(review_screen.screen(paper.data_root, "pb", paper.doc)), "desktop")
    assert "as it was before" not in page.get(f"/review/pb/{paper.doc}/not-mine").text  # it would have to be checked again


def test_a_name_in_a_quoted_line_is_masked_in_a_paper_that_comes_back(rfx):  # noqa: F811
    """The lines Review quotes from the page, and the boxes filled in from one, are masked in the kept files too."""
    root, doc = rfx.data_root, _id(rfx, "letterhead")
    rfx.doc, path = doc, review_files.staging_path(root, "pa", doc)
    line = {"page": 1, "about": "medicine", "line": "Samplezole 5 mg from Dr Quennell Osterby", "missing": "Samplezole"}
    path.write_text(not_mine._dump(json.loads(path.read_text(encoding="utf-8")) | {
        "unread_medicines": [line], "unread_lines": [{"page": 1, "id": 123456, "line": "Osterby 4.2 mmol/L"}],
        "allergy_lines": [{"table": "med_mentions", "index": 0, "word": "no", "line": "No allergies, Quennell Osterby"}]}), encoding="utf-8")
    not_mine.take_out(root, "pa", doc, "desktop", to="pb")
    review_mask.mask_and_rescrub(root, "pa", "Quennell Osterby", "names", "desktop")
    assert not any(b"Osterby" in raw for raw in _bytes(rfx).values())
    not_mine.put_back(root, "pa", doc, "desktop")
    back = json.loads(path.read_text(encoding="utf-8"))
    assert back["unread_medicines"] == [{"page": 1, "about": "medicine"}] and back["masked"] == 1


# ---- what nobody has checked, the parts of a text, and two presses at once ----


def _json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _put(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(not_mine._dump(data), encoding="utf-8", newline="\n")


@pytest.mark.parametrize("masked", [False, True])
def test_warnings_nobody_has_seen_go_along_with_a_paper_that_was_read_automatically(fx, masked):
    root, checks = fx.data_root, [{"table": "lab_results", "index": 1, "page": 1, "kind": "value_not_on_page"}, {"kind": "multiple_candidate_dates"}]
    doc = _auto_pair(root, checks=checks)[0]["doc_id"]
    vp = review_files.verified_path(root, "pa", doc)
    _put(vp, _json(vp) | {"clinician": "Dr Quennell Osterby"})
    not_mine.take_out(root, "pa", doc, "desktop", to="pb")
    who = "pb"
    if masked:  # what waits for the first person then was read by nobody either
        review_mask.mask_and_rescrub(root, "pa", "Quennell Osterby", "names", "desktop")
        not_mine.put_back(root, "pa", doc, "desktop")
        who = "pa"
    assert (who, doc) in review_queue.queue(root) and not review_files.verified_path(root, who, doc).exists()
    assert [bool(r["checks"]) for r in review_screen.screen(root, who, doc)["labs"]] == [False, True]


@pytest.fixture
def two_parts(paper, monkeypatch):
    """The checked paper, and another one that is a part of the same text."""
    paper.other = "00000000000000aa"
    _put(review_files.staging_path(paper.data_root, "pa", paper.other), _json(review_files.staging_path(paper.data_root, "pa", paper.doc)) | {"doc_id": paper.other, "status": "staged"})
    monkeypatch.setattr(not_mine, "together", lambda root, d: [d, *(x for x in (paper.doc, paper.other, "00000000000000bb") if x != d)])  # the last was never read
    return paper


def _all(fx):
    return {p: p.read_bytes() for d in ("verified", "staging", "events") for p in (fx.data_root / d).rglob("*") if p.is_file()}


@pytest.mark.parametrize("why", ["open", "unreadable"])
@pytest.mark.parametrize("to", ["", "pb"])
def test_a_text_moves_with_all_its_parts_or_not_at_all(two_parts, why, to):
    root, path = two_parts.data_root, review_files.staging_path(two_parts.data_root, "pa", two_parts.other)
    good = path.read_bytes()
    if why == "open":
        _put(path, _json(path) | {"reading": {"before": {"record": {}}}})
    else:
        path.write_bytes(good[:40])
    was = _all(two_parts)
    with pytest.raises(UserError, match="another part of this text"):
        not_mine.take_out(root, "pa", two_parts.doc, "desktop", to=to)
    assert _all(two_parts) == was
    path.write_bytes(good)
    not_mine.take_out(root, "pa", two_parts.doc, "desktop", to=to)
    assert {not_mine.holder(root, d) for d in (two_parts.doc, two_parts.other)} == {to}


def test_a_text_comes_back_with_all_its_parts_or_not_at_all(two_parts):
    root = two_parts.data_root
    not_mine.take_out(root, "pa", two_parts.doc, "desktop", to="pb")
    path = review_files.staging_path(root, "pb", two_parts.other)
    good = path.read_bytes()
    path.write_bytes(good[:40])
    was = _all(two_parts)
    with pytest.raises(UserError, match="can't be read"):
        not_mine.put_back(root, "pa", two_parts.doc, "desktop")
    assert _all(two_parts) == was
    path.write_bytes(good)
    not_mine.put_back(root, "pa", two_parts.doc, "desktop")
    assert {not_mine.holder(root, d) for d in (two_parts.doc, two_parts.other)} == {"pa"}


def _lines(*doses):
    return [{"page": 1, "name_raw": name, "dose_raw": dose, "context": "med_list"} for name, dose in zip(("Metformin", "Lisinopril"), doses, strict=False)]


@pytest.fixture
def marked(paper):
    """Two medicine lines were doubted: the person left the first as it is, and put the dose of the second right."""
    root, doc = paper.data_root, paper.doc
    vp, sp = review_files.verified_path(root, "pa", doc), review_files.staging_path(root, "pa", doc)
    kept = _json(sp)
    kept["record"]["med_mentions"] = _lines("1000 mg", "100 mg")
    kept["checks"] = [{"table": "med_mentions", "index": i, "page": 1, "kind": "name_not_on_page"} for i in (0, 1)]
    _put(sp, kept)
    _put(vp, _json(vp) | {"med_mentions": _lines("1000 mg", "10 mg"), "clinician": "Dr Quennell Osterby"})
    paper.doubted, paper.right = (paper_medicines.line_id(m["name_raw"], m["dose_raw"], None, m["context"]) for m in _lines("1000 mg", "10 mg"))
    return paper


def test_a_doubted_medicine_line_keeps_its_mark_with_the_next_person(marked):
    root, doc = marked.data_root, marked.doc

    def shown(who):
        found = paper_medicines.marks(root, who, doc)
        assert marked.right not in found
        return found.get(marked.doubted)

    said = shown("pa")
    assert said
    not_mine.take_out(root, "pa", doc, "desktop", to="pb")
    assert shown("pb") == said and not shown("pa")
    review_save.verify(root, "pb", doc, _form(review_screen.screen(root, "pb", doc)), "desktop")
    assert _json(review_files.verified_path(root, "pb", doc))["med_mentions"][0]["dose_raw"] == "1000 mg" and shown("pb") == said


def test_masking_a_name_while_the_paper_is_away_keeps_the_mark_and_masks_every_quoted_line(marked):
    root, doc = marked.data_root, marked.doc
    sp = review_files.staging_path(root, "pa", doc)
    _put(sp, _json(sp) | {"allergy_lines": [{"table": "med_mentions", "index": 0, "word": "no", "line": "No allergies, Quennell Osterby"}]})
    before = paper_medicines.marks(root, "pa", doc)
    not_mine.take_out(root, "pa", doc, "desktop", to="pb")
    review_mask.mask_and_rescrub(root, "pa", "Quennell Osterby", "names", "desktop")
    not_mine.put_back(root, "pa", doc, "desktop")
    assert paper_medicines.marks(root, "pa", doc) == before and marked.doubted in before
    assert not any(b"Osterby" in raw for raw in _bytes(marked).values())


def test_a_kept_reply_under_the_other_person_doesnt_hold_the_paper_up(paper):
    root, doc = paper.data_root, paper.doc
    theirs = review_files.staging_path(root, "pb", doc)
    _put(theirs, {"transcripts": {"rejected:whole": {"raw": "paid for"}}})
    not_mine.take_out(root, "pa", doc, "desktop", to="pb")
    assert not_mine.holder(root, doc) == "pb" and "rejected:whole" in _json(theirs)["transcripts"]
    not_mine.put_back(root, "pa", doc, "desktop")
    _put(theirs, {"record": _json(review_files.staging_path(root, "pa", doc))["record"], "status": "skipped"})
    with pytest.raises(UserError, match="already hold this paper"):
        not_mine.take_out(root, "pa", doc, "desktop", to="pb")


def test_two_presses_at_once_go_one_after_the_other(paper, monkeypatch):
    root, doc = paper.data_root, paper.doc
    files, inside, most, said = _bytes(paper), [], [], []
    for name in ("_copies", "read"):
        def slow(*a, _real=getattr(not_mine, name), **k):  # noqa: B008 - keeps each real function as it was before the patch
            inside.append(threading.get_ident())
            most.append(len(set(inside)))
            time.sleep(0.01)
            try:
                return _real(*a, **k)
            finally:
                inside.remove(threading.get_ident())
        monkeypatch.setattr(not_mine, name, slow)

    def press(what):
        try:
            what()
        except UserError as exc:
            said.append(str(exc))

    presses = [threading.Thread(target=press, args=(what,)) for what in (
        lambda: not_mine.take_out(root, "pa", doc, "desktop", to="pb"), lambda: not_mine.take_out(root, "pa", doc, "desktop"),
        lambda: not_mine.give(root, {doc: "pb"}, "desktop", picked=True))]
    for t in presses:
        t.start()
    for t in presses:
        t.join(30)
    assert max(most) == 1 and len(said) <= 1
    if not_mine.is_away(root, "pa", doc):
        not_mine.put_back(root, "pa", doc, "desktop")
    assert _bytes(paper) == files


def test_a_paid_reply_under_the_other_person_stays_there_when_the_paper_comes_back(paper, monkeypatch):
    root, doc = paper.data_root, paper.doc
    theirs, reply = review_files.staging_path(root, "pb", doc), {"transcripts": {"main": {"reply": {"paid": "once"}}}}
    _put(theirs, reply)
    files = _bytes(paper)
    not_mine.take_out(root, "pa", doc, "desktop", to="pb")
    real = not_mine._Steps.file_under

    def full(self, *a, **k):  # the disk fills up after the reply was written back
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(not_mine._Steps, "file_under", full)
        with pytest.raises(OSError):
            not_mine.put_back(root, "pa", doc, "desktop")
    assert not_mine.holder(root, doc) == "pb" and "record" in _json(theirs)  # nothing half done
    monkeypatch.setattr(not_mine._Steps, "file_under", real)
    not_mine.put_back(root, "pa", doc, "desktop")
    assert _bytes(paper) == files and _json(theirs) == reply and not_mine.holder(root, doc) == "pa"


def test_a_paid_reply_comes_back_through_a_third_person(paper):
    root, doc = paper.data_root, paper.doc
    (root / "private" / "profiles.toml").write_text(
        (root / "private" / "profiles.toml").read_text(encoding="utf-8") + '\n[profiles.pc]\ndisplay_name = "Third"\n', encoding="utf-8")
    theirs, reply = review_files.staging_path(root, "pb", doc), {"transcripts": {"main": {"reply": {"paid": "once"}}}}
    _put(theirs, reply)
    files = _bytes(paper)
    not_mine.take_out(root, "pa", doc, "desktop", to="pb")
    not_mine.take_out(root, "pb", doc, "desktop", to="pc")
    assert not theirs.exists() and not_mine.holder(root, doc) == "pc"
    not_mine.put_back(root, "pa", doc, "desktop")
    assert _json(theirs) == reply and not review_files.staging_path(root, "pc", doc).exists()
    assert _bytes(paper) == files


def test_a_damaged_file_is_named_with_what_to_do(paper):
    root, doc = paper.data_root, paper.doc
    not_mine.take_out(root, "pa", doc, "desktop", to="pb")
    path = review_files.staging_path(root, "pb", doc)
    good = path.read_bytes()
    path.write_bytes(good[:40])
    with pytest.raises(UserError, match=rf"file waiting on Review in .*'s records \(staging/pb/{doc}\.json.*Manage versions"):
        not_mine.put_back(root, "pa", doc, "desktop")
    path.write_bytes(good)
    not_mine.put_back(root, "pa", doc, "desktop")


def _whose(root, doc):
    return inventory.Inventory.load(root / "private" / "inventory.json").entries[doc].profile


@pytest.fixture
def unread_part(two_parts):
    """The third part of the text, which nobody has read yet, is on the Inventory."""
    path = two_parts.data_root / "private" / "inventory.json"
    inv = inventory.Inventory.load(path)
    inv.entries["00000000000000bb"] = dataclasses.replace(inv.entries[two_parts.doc], doc_id="00000000000000bb", profile=None)
    path.write_text(inv.to_json(), encoding="utf-8")
    return two_parts


def test_a_part_nobody_has_read_goes_with_the_text_on_the_inventory_and_back(unread_part, monkeypatch):
    root, unread = unread_part.data_root, "00000000000000bb"
    with monkeypatch.context() as m:  # a failure after the Inventory was written takes that back too
        m.setattr(not_mine._Steps, "remove", lambda *a: (_ for _ in ()).throw(OSError("locked")))
        with pytest.raises(OSError):
            not_mine.take_out(root, "pa", unread_part.doc, "desktop", to="pb")
    assert _whose(root, unread) is None and not_mine.holder(root, unread_part.doc) == "pa"
    not_mine.take_out(root, "pa", unread_part.doc, "desktop", to="pb")
    assert _whose(root, unread) == "pb"
    not_mine.put_back(root, "pa", unread_part.doc, "desktop")
    assert _whose(root, unread) is None


def test_a_part_read_while_the_text_was_away_stays_with_whoever_it_was_read_for(unread_part):
    root, unread = unread_part.data_root, "00000000000000bb"
    not_mine.take_out(root, "pa", unread_part.doc, "desktop", to="pb")
    _put(review_files.staging_path(root, "pb", unread), {"doc_id": unread, "profile": "pb", "status": "staged", "record": {}})
    not_mine.put_back(root, "pa", unread_part.doc, "desktop")
    assert _whose(root, unread) == "pb"


def test_the_page_lists_what_was_entered_from_the_paper_and_changes_none_of_it(paper):
    from diagnoser import events, issues, regimen

    root, doc = paper.data_root, paper.doc

    def put(kind, **fields):
        ev = events.new(kind, **fields)
        events.append(root, "pa", "desktop", ev)
        return ev

    key = f"paper_line:{doc}:0123456789abcdef"
    for item, name in (("it-00000000000000a1", "Glimmerol"), ("it-00000000000000a2", "Takenbackine")):
        put(regimen.ADDED, item_id=item, name=name, item_kind="rx", ingredients=[name], reconciles=key)
        started = put(regimen.STARTED, item_id=item, date="2026-01-05", precision="day", reconciles=key)
    put(regimen.ENTRY_UNDONE, item_id="it-00000000000000a2", entry_id=started["id"])  # "That was a mistake"
    put(issues.REPORTED, issue_id="is-00000000000000b1", issue="Wobbly knee", from_condition={"doc_id": doc, "line": "x"})
    put(issues.REPORTED, issue_id="is-00000000000000b2", issue="Typed by hand")
    assert not_mine.entered_from(root, "pa", [doc]) == not_mine.Entered(("Glimmerol",), ("Wobbly knee",))
    page = _client(paper).get(f"/review/pa/{doc}/not-mine").text
    assert "Medicine: Glimmerol" in page and "Issue: Wobbly knee" in page and "Takenbackine" not in page and "Typed by hand" not in page
    not_mine.take_out(root, "pa", doc, "desktop")
    assert not_mine.entered_from(root, "pa", [doc]) == not_mine.Entered(("Glimmerol",), ("Wobbly knee",))
    assert "Medicine: Glimmerol" in _client(paper).get(f"/review/pa/{doc}/not-mine").text


def test_a_saved_briefs_page_says_what_was_taken_back_since_and_the_brief_stays_as_it_was(paper):
    import calendar
    import os

    from diagnoser import brief_agent, events, regimen
    from diagnoser.fixtures import write_demo_brief

    root, doc, day = paper.data_root, paper.doc, "2026-11-30"
    item = "it-00000000000000a1"
    for kind, fields in ((regimen.ADDED, {"name": "Glimmerol", "item_kind": "rx", "ingredients": ["Glimmerol"]}),
                         (regimen.STARTED, {"date": "2026-01-05", "precision": "day"})):
        events.append(root, "pa", "desktop", events.new(kind, "2026-11-01T09:00:00Z", item_id=item, **fields))
    started = [ev for _, ev in events.read(root, (regimen.STARTED,), "pa")][0]
    write_demo_brief(paper, "pa", day)
    saved = brief.export_dir(root, "pa", day) / brief.INPUT
    _put(saved, {"kind": brief.KIND, "profile": "pa", "generated": day, "cited": [{"label": "A1", "doc_id": doc, "page": 1}],
                 "sections": {"medications": {"rows": [{"name": "Glimmerol"}], "planned": {"rows": []}, "stopped": {"rows": []}}}})

    def saved_on(*when):
        at = calendar.timegm((*when, 0, 0, 0))
        os.utime(saved, (at, at))

    saved_on(2026, 11, 30, 12, 0, 0)
    page = _client(paper)
    assert "taken back since" not in page.get(f"/briefs/pa/{day}").text
    events.append(root, "pa", "desktop", events.new(regimen.ENTRY_UNDONE, "2026-11-30T13:00:00Z", item_id=item, entry_id=started["id"]))
    saved_on(2026, 11, 30, 14, 0, 0)
    assert "taken back since" not in page.get(f"/briefs/pa/{day}").text  # taken back before the brief was saved
    saved_on(2026, 11, 30, 12, 0, 0)
    kept, agents = saved.read_bytes(), brief_agent.saved(root, "pa", day)
    not_mine.take_out(root, "pa", doc, "desktop", to="pb")
    said = page.get(f"/briefs/pa/{day}").text
    assert "Something in this brief has been taken back since it was saved." in said
    assert "The paper it cites as A1 is out of these records now." in said and "An entry for Glimmerol was taken back" in said
    assert saved.read_bytes() == kept and brief_agent.saved(root, "pa", day) == agents  # what agents read is unchanged
    not_mine.put_back(root, "pa", doc, "desktop")
    assert "The paper it cites" not in page.get(f"/briefs/pa/{day}").text
