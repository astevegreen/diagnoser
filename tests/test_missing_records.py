"""Reports the records mention but don't hold (missing_records.py) and their place on the Trends page."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date
from html import unescape

import pytest
from conftest import confirm_settings
from fastapi.testclient import TestClient

from diagnoser import cli, events, followups, missing_records, panel_drafts, review_save, rowkey, trends, untraced
from diagnoser.fixtures import OWNER
from diagnoser.rebuild import SCHEMA, dump_hash, run_rebuild
from diagnoser.records import SCHEMA as RECORDS_SCHEMA
from diagnoser.serve import loose_ends
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

TODAY = date(2025, 6, 1)
ORIGIN = "http://127.0.0.1:8791"
NOTE, LATER, REPORT = "a000000000000001", "a000000000000002", "a000000000000003"


class Cache:
    """A small synthetic cache in memory."""

    def __init__(self):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA + RECORDS_SCHEMA + rowkey.SCHEMA)
        self.conn.executemany("INSERT INTO profiles (profile_id, token) VALUES (?, ?)", [(1, "pa"), (2, "pb")])

    def doc(self, doc_id, day, *lines, doc_type="visit_note", facility=None, local=False, pid=1, section=None):
        self.conn.execute("INSERT INTO documents (doc_id, profile_id, doc_type, doc_date, facility, status, extractor_version) VALUES (?, ?, ?, ?, ?, 'verified', ?)",
                          (doc_id, pid, doc_type, day, facility, "text-note-text-1" if local else "x"))
        for n, text in enumerate(lines, 1):
            self.conn.execute("INSERT INTO notes (doc_id, page, line, line_end, section, text) VALUES (?, ?, ?, ?, ?, ?)",
                              (doc_id, None if local else n, 1 if local else None, text.count("\n") + 1 if local else None, section, text))
        return self

    def imaging(self, doc_id, modality, region, impression=None):
        self.conn.execute("INSERT INTO imaging_studies (doc_id, page, modality, region, impression) VALUES (?, 1, ?, ?, ?)", (doc_id, modality, region, impression))
        return self

    def lab(self, doc_id, name, day, loinc=None):
        self.conn.execute("INSERT INTO lab_results (doc_id, page, analyte_raw, loinc, collected_at) VALUES (?, 1, ?, ?, ?)", (doc_id, name, loinc, day))
        return self

    def follow_up(self, doc_id, text, due_by=None, status="open"):
        self.conn.execute("INSERT INTO follow_ups (doc_id, page, text, due_by, status) VALUES (?, 1, ?, ?, ?)", (doc_id, text, due_by, status))
        return self

    def find(self, profile="pa"):
        return missing_records.find(self.conn, profile, trends.open_follow_ups(self.conn, profile, today=TODAY), TODAY)

    def titles(self, profile="pa"):
        return [(g.kind, g.title) for g in self.find(profile)]


@pytest.fixture
def cache():
    c = Cache()
    yield c
    c.conn.close()


# ---- what a line lists -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("line, title, when", [
    ("Compared with the MRI of March 2023, no change.", "MRI", "March 2023"),
    ("No significant change compared to prior CT of 3/2023.", "CT", "3/2023"),
    ("Comparison: MRI left knee 03/10/2023.", "MRI, left knee", "03/10/2023"),
    ("MRI of the left knee on March 3, 2023 showed a tear.", "MRI, left knee", "March 3, 2023"),
    ("The outside MRI of March 2023 was not available for review.", "MRI", "March 2023"),
    ("Recommend comparison with the outside MRI of March 2023.", "MRI", "March 2023"),
    ("MRI of the knee March 2023, recommend follow-up in 6 months.", "MRI, knee", "March 2023"),
    ("MRI ordered in March 2023 showed a tear.", "MRI", "March 2023"),
    ("Last colonoscopy 2019 was normal.", "colonoscopy", "2019"),
    ("Compared with the MRI of March.", "MRI", "March"),
    ("Stable relative to the prior CT.", "CT", ""),
    ("X-rays in May 2023 were negative.", "X-ray", "May 2023"),
    ("An echocardiogram showed normal function.", "echocardiogram", ""),
    ("MRI: no acute findings.", "MRI", ""),
    ("Follow up after the MRI of March 2023 showed a tear.", "MRI", "March 2023"),
    ("XR left knee 2021 showed arthritis.", "X-ray, left knee", "2021"),
    ("Chest XR in 2021 was clear.", "X-ray, chest", "2021"),
    ("MRI in 2023 for evaluation of headaches showed no lesion.", "MRI", "2023"),
    ("CT in 2023 for back pain showed a kidney stone.", "CT", "2023"),
    ("MRI brain and cervical spine 2021 reviewed.", "MRI, cervical spine and head", "2021"),
])
def test_a_study_spoken_of_as_done_lists(cache, line, title, when):
    gap, = cache.doc(NOTE, "2024-06-01", line).find()
    assert (gap.kind, gap.title, gap.when) == ("study", title, when)
    assert gap.mentions[0]["line"] == line and gap.mentions[0]["doc_id"] == NOTE and gap.mentions[0]["doc_date"] == "2024-06-01"


@pytest.mark.parametrize("line", [
    # negated
    "No prior MRI is available.", "Never had a colonoscopy.", "MRI was not done in 2023.", "No X-ray, CT or MRI was done in 2023.", "Denies prior MRI.",
    "Comparison: None.", "Not compared with the MRI of 2023.", "She hasn't had an MRI since 2015.",
    # hypothetical or only planned
    "Recommend MRI of the knee in March 2024.", "Consider CT chest if symptoms persist.", "If symptoms persist, MRI of the knee.", "Repeat MRI in 6 months.",
    "MRI scheduled for March 2025.", "MRI on March 3, 2025.", "MRI was ordered in March 2023.", "Due for mammogram in 2023.", "CT may show more.",
    "MRI is more sensitive compared with CT.",
    "MRI no longer needed.", "Schedule MRI of the brain, no contrast.", "Plan: MRI knee, no contrast.", "Follow up after MRI is completed.",
    "MRI: no longer needed.", "MRI knee: no contrast.", "Surgery pending MRI in June 2024.", "No surgery until MRI in June 2024.",
    "Return once the MRI is done.", "Call when the CT is reviewed.",
    # family
    "Mother had an MRI in 2019 that showed lesions.", "Family history: brother, colonoscopy 2018 positive.",
    # other meanings
    "Moved to the US in March 2023.", "Ultrasound-guided injection in 2023.", "Please call us in March 2023.",
    "Started metformin XR in March 2023.", "Continue metformin XR 500 mg daily, A1c normal.", "Continue metformin XR for back pain, normal A1c.", "Mild MR noted.",
])
def test_negated_hypothetical_and_family_studies_never_list(cache, line):
    assert cache.doc(NOTE, "2024-06-01", line).find() == []


@pytest.mark.parametrize("line, specialty", [
    ("Referred to cardiology for palpitations.", "cardiology"), ("Cardiology referral placed.", "cardiology"),
    ("No improvement, referred to physical therapy.", "physical therapy"), ("I will refer you to a dermatologist.", "dermatology"),
    ("Refer to Dr. Xyzzy, cardiology.", "cardiology"),
])
def test_a_referral_with_no_later_visit_lists(cache, line, specialty):
    assert cache.doc(NOTE, "2024-06-01", line).titles() == [("referral", f"Visit note from {specialty}")]


@pytest.mark.parametrize("line", [
    "Not referred to cardiology.", "No referral to neurology needed.", "She declined referral to psychiatry.", "Consider referral to neurology.",
    "Referral to dermatology if it returns.", "Mother was referred to oncology.", "Refer to cardiology note.", "Refer to the table below.",
    "Was referred to cardiology and has been seen.", "Referred by cardiology for follow-up.", "Thank you for referring him to our cardiology clinic.",
    "Previously referred to urology.", "Referred pain to the shoulder.",
])
def test_negated_hypothetical_done_and_family_referrals_never_list(cache, line):
    assert cache.doc(NOTE, "2024-06-01", line).find() == []


def test_a_heading_puts_the_lines_under_it_in_family_history_or_a_plan(cache):
    cache.doc(NOTE, "2024-06-01", "# Visit\n\nFamily History:\nMRI in 2019 showed lesions.\n\nAssessment:\nCT in 2020 showed a cyst.\n\nPlan:\nMRI knee March 2024\n", local=True)
    assert cache.titles() == [("study", "CT")]


# ---- what the records hold ---------------------------------------------------------------------------------------


def _mri(cache, day="2023-03-12", region="left knee", modality="MRI"):
    return cache.doc(REPORT, day, doc_type="imaging_report").imaging(REPORT, modality, region)


@pytest.mark.parametrize("held, listed", [
    ({}, False), ({"modality": "MR"}, False), ({"region": "right knee"}, True), ({"region": "brain"}, True), ({"modality": "CT"}, True),
    ({"day": "2023-04-10"}, False), ({"day": "2023-06-01"}, True), ({"day": "2022-03-12"}, True), ({"day": "2023"}, False),
])
def test_a_held_report_of_the_same_study_date_and_part_settles_it(cache, held, listed):
    _mri(cache, **held).doc(NOTE, "2024-06-01", "Compared with the MRI of the left knee of March 2023.")
    assert bool(cache.find()) is listed


@pytest.mark.parametrize("line, held, listed, offered", [
    ("MRI in 2023 for evaluation of headaches showed no lesion.", {"region": "brain"}, False, False),
    ("CT in 2023 for back pain showed a kidney stone.", {"modality": "CT", "region": "abdomen"}, False, False),
    ("Compared with the MRI of the back in March 2023.", {"region": "Lumbar"}, False, False),
    ("Compared with the MRI of the neck in March 2023.", {"region": "Cervical spine"}, False, False),
    ("Compared with the CT of the liver in March 2023.", {"modality": "CT", "region": "Abdomen"}, False, False),
    ("Compared with the CT of the sinuses in March 2023.", {"modality": "CT", "region": "head"}, True, True),
    ("Compared with the CT of the heart in March 2023.", {"modality": "CT", "region": "chest"}, True, True),
    ("Compared with the MRI of the back in March 2023.", {"region": "Cervical spine"}, True, True),
    ("Compared with the CT of the cervical spine in March 2023.", {"modality": "CT", "region": "neck"}, True, True),
    ("Compared with the MRI of the abdomen in March 2023.", {"region": "Liver"}, True, True),
    ("Compared with the MRI of the leg in March 2023.", {"region": "Knee"}, True, True),
    ("Compared with the MRI of the meniscus in March 2023.", {"region": "Knee"}, True, True),
    ("Compared with the MRI of the lumbar spine in March 2023.", {"region": "Cervical spine"}, True, False),
    ("Compared with the MRI of the ankle in March 2023.", {"region": "Knee"}, True, False),
])
def test_another_name_for_the_part_settles_it_and_an_unsure_one_is_offered(cache, line, held, listed, offered):
    _mri(cache, **held).doc(NOTE, "2024-06-01", line)
    gaps = cache.find()
    assert bool(gaps) is listed and bool(gaps and gaps[0].maybe) is offered


def test_mitral_regurgitation_isnt_an_mri(cache):
    assert cache.doc(NOTE, "2024-06-01", "Echocardiogram in 2023 showed mild MR.").titles() == [("study", "echocardiogram")]


def test_a_study_dated_only_to_a_year_belongs_to_its_own_document(cache):
    """Two notes may mean two studies, so a mark on one must not settle the other."""
    cache.doc(NOTE, "2024-06-01", "MRI 2023 reviewed.").doc(LATER, "2024-08-01", "MRI 2023 reviewed.")
    assert len({g.key for g in cache.find()}) == 2
    cache.doc(NOTE[:-1] + "7", "2024-06-01", "MRI knee 2022 reviewed.").doc(NOTE[:-1] + "8", "2024-08-01", "MRI knee 2022 reviewed.")
    assert len(cache.find()) == 3


@pytest.mark.parametrize("due", ["2025-08-01", "2024-08-01", None])
def test_a_follow_up_waiting_for_a_study_doesnt_list_the_study(cache, due):
    cache.doc(NOTE, "2024-02-01").follow_up(NOTE, "Return once the MRI is done and reviewed.", due)
    assert "study" not in {kind for kind, _t in cache.titles()}


def test_a_report_that_doesnt_say_its_date_or_part_is_offered_not_taken(cache):
    _mri(cache, day=None).doc(NOTE, "2024-06-01", "Compared with the MRI of the left knee of March 2023.")
    gap, = cache.find()
    assert [d["doc_id"] for d in gap.maybe] == [REPORT]


def test_an_undated_mention_is_settled_by_an_earlier_report_only(cache):
    cache.doc(NOTE, "2024-06-01", "MRI of the left knee showed a tear.")
    _mri(cache, day="2024-09-01")
    assert len(cache.find()) == 1
    cache.conn.execute("UPDATE documents SET doc_date = '2024-01-01' WHERE doc_id = ?", (REPORT,))
    assert cache.find() == []


def test_a_report_never_lists_its_own_study_but_lists_the_one_it_compares_with(cache):
    cache.doc(REPORT, "2024-03-10", doc_type="imaging_report").imaging(REPORT, "MRI", "left knee", "MRI of the left knee showed a tear. Compared with the prior MRI, larger.")
    gap, = cache.find()
    assert gap.mentions[0]["line"] == "Compared with the prior MRI, larger."
    cache.doc(LATER, "2023-01-01", doc_type="imaging_report").imaging(LATER, "MRI", "left knee")
    assert cache.find() == []


def test_a_local_notes_text_is_searched_with_its_line_and_can_be_the_report(cache):
    cache.doc(NOTE, "2024-06-01", "# Clinic visit\n\nCompared with the MRI\nof the left knee of March 2023,\nno change.\n", local=True)
    gap, = cache.find()
    assert gap.mentions[0]["place"] == {"line": 3, "line_end": 5} and gap.title == "MRI, left knee"
    cache.doc(REPORT, "2023-03-12", "# MRI of the left knee\n\nThere is a small tear.\n", doc_type="imaging_report", local=True)
    assert cache.find() == []


def test_a_letter_titled_with_the_study_is_offered_not_taken(cache):
    cache.doc(NOTE, "2024-06-01", "Compared with the MRI of March 2023.")
    cache.doc(LATER, "2023-03-20", "About your MRI\n\nPlease call the office.\n", doc_type="letter", local=True)
    gap, = cache.find()
    assert [d["doc_id"] for d in gap.maybe] == [LATER]


def test_a_later_visit_note_settles_a_referral(cache):
    cache.doc(NOTE, "2024-06-01", "Referred to cardiology for palpitations.")
    cache.doc("a000000000000009", "2024-01-01", "Seen by cardiology.")  # earlier
    cache.doc("b000000000000001", "2024-07-01", "Seen by cardiology.", pid=2)  # someone else's
    cache.doc(LATER, "2024-07-01", "Still waiting for the cardiology appointment.")
    gap, = cache.find()
    assert [d["doc_id"] for d in gap.maybe] == [LATER]
    cache.doc(REPORT, "2024-08-01", "Rhythm normal.", facility="Synthetic Cardiology Associates")
    assert cache.find() == []


@pytest.mark.parametrize("line, settled", [("Was seen by cardiology last week.", True), ("Has not been seen by cardiology.", False), ("Will be seen by cardiology soon.", False),
                                           ("Mother was seen by cardiology.", False)])
def test_only_a_line_that_says_the_person_was_seen_settles_a_referral(cache, line, settled):
    cache.doc(NOTE, "2024-06-01", "Referred to cardiology.").doc(LATER, "2024-08-01", line)
    assert bool(cache.find()) is not settled


def test_a_referral_the_owner_closed_as_a_follow_up_doesnt_come_back_from_the_note(cache):
    cache.doc(NOTE, "2024-06-01", "Referred to cardiology.").follow_up(NOTE, "Referral to cardiology", status="dismissed")
    assert cache.find() == []


def test_a_dated_lab_test_with_no_result_lists_and_one_with_it_doesnt(cache):
    cache.doc(REPORT, "2024-01-05", doc_type="lab_report").lab(REPORT, "Ferritin", "2024-01-05")
    cache.doc(NOTE, "2024-06-01", "Ferritin was 40 in March 2023.", "Ferritin was 55 in January 2024.", "Ferritin was low.", "Ferritin was 2000 ng/mL.", "Labs from May 2022 were normal.",
              "Started ferritin tablets in March 2022, dose 2 daily.")
    assert cache.titles() == [("study", "Blood tests"), ("study", "Ferritin result")]


def test_one_dated_study_named_in_two_documents_is_one_item(cache):
    cache.doc(NOTE, "2024-06-01", "Compared with the MRI of March 2023.").doc(LATER, "2024-08-01", "MRI in March 2023 showed a tear.")
    gap, = cache.find()
    assert [m["doc_id"] for m in gap.mentions] == [NOTE, LATER]


def test_a_line_a_document_repeats_shows_once(cache):
    cache.doc(NOTE, "2024-06-01", "Compared with the MRI of March 2023.", "Referred to cardiology.", "Compared with the MRI of March 2023.", "Referred to cardiology.")
    assert [len(g.mentions) for g in cache.find()] == [1, 1]


# ---- follow-ups --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text, due, listed", [
    ("Repeat the knee MRI.", "2024-08-01", True), ("Repeat the knee MRI.", "2025-08-01", False), ("Repeat the knee MRI.", None, False),
    ("Repeat the knee MRI.", "2025-06", False), ("Repeat the knee MRI if pain returns.", "2024-08-01", False), ("No repeat MRI.", "2024-08-01", False),
])
def test_an_overdue_follow_up_with_no_answer_lists(cache, text, due, listed):
    cache.doc(NOTE, "2024-02-01").follow_up(NOTE, text, due)
    assert cache.titles() == ([("follow_up", "An answer to a follow-up")] if listed else [])


def test_a_follow_up_the_scanner_finds_an_answer_to_doesnt_list(cache):
    cache.doc(NOTE, "2024-02-01").follow_up(NOTE, "Repeat the knee MRI.", "2024-08-01")
    _mri(cache, day="2024-08-05")
    assert cache.find() == []


def test_an_accepted_panel_settles_its_follow_up(cache):
    lipid = panel_drafts.accepted(next(d for d in panel_drafts.DRAFTS if "lipid" in d.panel_id))
    code = lipid["tests"][0]["codes"][0]
    cache.doc(NOTE, "2024-02-01").follow_up(NOTE, "Repeat the lipid panel.", "2024-08-01")
    cache.doc(REPORT, "2024-08-02", doc_type="lab_report").lab(REPORT, "Zq", "2024-08-02", code)
    assert cache.titles() == [("follow_up", "An answer to a follow-up")]
    cache.conn.execute("INSERT INTO events (profile_id, machine, day, seq, ts, kind, payload) VALUES (1, 'm', '2025-01-01', 1, '2025-01-01T00:00:00Z', 'panel_accepted', ?)",
                       (json.dumps({"kind": "panel_accepted", "ts": "2025-01-01T00:00:00Z"} | lipid),))
    assert cache.find() == []


def test_an_overdue_referral_is_one_item(cache):
    cache.doc(NOTE, "2024-02-01").follow_up(NOTE, "Referral to cardiology.", "2024-04-01")
    assert cache.titles() == [("referral", "Visit note from cardiology")]


def test_each_document_is_judged_once_however_often_a_referral_repeats(cache, monkeypatch):
    """The page searches on every load: judging again at each mention made a few long notes take minutes."""
    ids = [f"{n:016x}" for n in range(1, 9)]
    for n, doc_id in enumerate(ids):
        cache.doc(doc_id, f"2024-01-{n + 1:02d}", "Referred to cardiology.\n" * 20, local=True)
    seen, judge = [], missing_records._visit
    monkeypatch.setattr(missing_records, "_visit", lambda doc, specialty: seen.append((doc.doc_id, specialty)) or judge(doc, specialty))
    assert len(cache.find()) == len(ids)
    assert sorted(seen) == [(d, "cardiology") for d in ids]


def test_each_person_has_only_their_own(cache):
    cache.doc(NOTE, "2024-06-01", "Compared with the MRI of March 2023.")
    assert cache.find("pb") == []


# ---- the page ----------------------------------------------------------------------------------------------------

VISIT = "c000000000000001"
MRI_LINE = "Compared with the MRI of the left knee of March 2023, no change."


def _write(fx, doc_id=VISIT, **fields):
    folder = fx.data_root / "verified" / "pa"
    folder.mkdir(parents=True, exist_ok=True)
    doc = {"doc_id": doc_id, "source_kind": "digital", "doc_type": "visit_note", "doc_date": "2024-02-01", "pages": 1, "revision": 1, "machine": "desktop",
           "verified_at": "2024-02-02T12:00:00Z", "facility": "Quibble Synthetic Clinic"} | fields
    (folder / f"{doc_id}.json").write_text(json.dumps(doc), encoding="utf-8")


@pytest.fixture
def mfx(fx):
    _write(fx, notes=[{"page": 1, "text": MRI_LINE}], follow_ups=[{"page": 1, "text": "Repeat the wrist ultrasound.", "due_by": "2024-05-01"}])
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=8791, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _section(fx, client=None) -> str:
    r = (client or _client(fx)).get("/trends?profile=pa")
    assert r.status_code == 200
    return re.search(r'<section id="not-found">.*?</section>', r.text, re.S).group(0)


def _text(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _key(fx, kind) -> str:
    return next(k for k in map(unescape, re.findall(r'name="gap" value="([^"]+)"', _section(fx))) if k.startswith(kind) and (VISIT in k or kind == "study"))


def _post(fx, path, **form):
    return _client(fx).post(f"/trends/pa/{path}", data=form, headers={"Origin": ORIGIN})


def _marks(fx):
    return [ev for _p, ev in events.read(fx.data_root, (missing_records.MARKED,), "pa")]


def _open_part(fx) -> str:
    return re.split(r"<h3>Asked for|<details", _section(fx))[0]


def test_the_page_shows_the_line_its_document_and_date(mfx):
    text = _text(_section(mfx))
    assert "Mentioned, not found here" in text and MRI_LINE in text and "Repeat the wrist ultrasound." in text
    assert "visit note, 1 Feb 2024" in text and VISIT in text and "page 1 of" in text
    assert "missed" not in text.lower()


def _nothing_to_list(fx):
    for path in (fx.data_root / "verified" / "pa").glob("[0-9a-f]*.json"):
        path.unlink()
    _write(fx)


def test_an_empty_list_never_says_the_records_are_complete(mfx):
    _nothing_to_list(mfx)
    run_rebuild(mfx.ctx, mfx.cfg)
    assert "This doesn't mean the records are complete" in _text(_section(mfx))


def test_a_database_behind_the_files_is_said_and_empty_isnt_reassuring(mfx):
    _nothing_to_list(mfx)
    run_rebuild(mfx.ctx, mfx.cfg)
    _write(mfx, doc_id="c000000000000002", notes=[{"page": 1, "text": MRI_LINE}])
    text = _text(_section(mfx))
    assert "The database is behind your files, so this list may be out of date." in text
    assert "that isn't a sign that nothing is missing" in text and "No mention without its report" not in text


def test_an_event_file_that_cant_be_read_is_said(mfx):
    path = events.append(mfx.data_root, "pa", "desktop", events.new("zz", "2024-01-01T00:00:00Z"))
    path.write_bytes(path.read_bytes() + b'{"id": "ev-1", "ki')
    assert "Some lines in the event files can't be read, so a mark or a closed follow-up may be missing here." in _text(_section(mfx))


@pytest.mark.parametrize("module, name", [(events, "problem"), (loose_ends, "_database")])
def test_a_check_that_fails_is_said(mfx, monkeypatch, module, name):
    def fail(*a, **k):
        raise OSError("C:/secret/path")

    monkeypatch.setattr(module, name, fail)
    text = _text(_section(mfx))
    assert "couldn't be checked" in text and "secret" not in text


def test_a_search_that_fails_is_said_and_the_charts_stay(mfx, monkeypatch):
    monkeypatch.setattr(missing_records, "find", lambda *a, **k: 1 / 0)
    text = _text(_section(mfx))
    assert "This list couldn't be checked" in text and "That isn't a sign that nothing is missing." in text


def test_no_database_shows_no_list(fx):
    r = _client(fx).get("/trends")
    assert "There is no records database yet" in r.text and "not-found" not in r.text


def test_unread_documents_and_local_notes_are_said(mfx):
    conn = sqlite3.connect(mfx.ctx.cache_db)
    try:
        conn.execute("INSERT INTO documents (doc_id, profile_id, source_kind, status) VALUES ('c0000000000000aa', 1, 'digital', 'staged')")
        conn.execute("INSERT INTO documents (doc_id, profile_id, source_kind, status, extractor_version) VALUES ('c0000000000000ab', 1, 'text', 'verified', 'text-note-text-1')")
        conn.commit()
    finally:
        conn.close()
    text = _text(_section(mfx))
    assert "read in yet" in text and "Text finds less" in text


# ---- marks -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind, line", [("study", MRI_LINE), ("follow_up", "Repeat the wrist ultrasound.")])
@pytest.mark.parametrize("status, label", [("have", "have it"), ("asked", "asked for it"), ("not_needed", "not needed")])
def test_a_mark_moves_the_item_survives_a_rebuild_and_undoes(mfx, kind, line, status, label):
    r = _post(mfx, "missing", gap=_key(mfx, kind), status=status)
    assert r.status_code == 303 and r.headers["location"] == "/trends?profile=pa&msg=missing_marked#not-found"
    ev, = _marks(mfx)
    assert (ev["gap"], ev["status"], ev["doc_id"]) == (kind, status, VISIT)
    assert line not in _open_part(mfx) and label in _text(_section(mfx))
    run_rebuild(mfx.ctx, mfx.cfg)
    assert line not in _open_part(mfx) and line in _section(mfx)
    assert _post(mfx, "missing", gap=_key(mfx, kind), status="open").status_code == 303
    assert line in _open_part(mfx)


def test_marks_follow_a_new_revision(mfx):
    for kind in ("study", "follow_up"):
        assert _post(mfx, "missing", gap=_key(mfx, kind), status="not_needed").status_code == 303
    path = mfx.data_root / "verified" / "pa" / f"{VISIT}.json"
    before = json.loads(path.read_text(encoding="utf-8"))
    after = before | {"revision": 2, "notes": [{"page": 1, "text": "New first row."}, {"page": 1, "text": MRI_LINE + " Stable."}],
                      "follow_ups": [{"page": 1, "text": "Repeat the right wrist ultrasound.", "due_by": "2024-05-01"}]}
    path.write_text(json.dumps(after), encoding="utf-8")
    events.append(mfx.data_root, "pa", "desktop", events.new(
        rowkey.REVISED, doc_id=VISIT, revision=2, **{"from": rowkey.stamp(before), "to": rowkey.stamp(after)}, rows=rowkey.renames(before, after, {})))
    counts, _ = run_rebuild(mfx.ctx, mfx.cfg)
    assert counts["decisions_untraced"] == 0
    assert "Repeat the right wrist" not in _open_part(mfx) and "of March 2023" not in _open_part(mfx)
    assert "Repeat the right wrist" in _section(mfx)


def test_a_follow_up_mark_whose_correction_isnt_here_is_counted_as_untraced(mfx):
    _post(mfx, "missing", gap=_key(mfx, "follow_up"), status="have")
    _write(mfx, follow_ups=[{"page": 1, "text": "Repeat the wrist ultrasound soon.", "due_by": "2024-05-01"}], revision=2)
    assert run_rebuild(mfx.ctx, mfx.cfg)[0]["decisions_untraced"] == 1
    ev = _marks(mfx)[0]
    events.append(mfx.data_root, "pa", "desktop", events.new(missing_records.MARKED, "2999-01-01T00:00:00Z", gap="follow_up", doc_id=VISIT, row_key=ev["row_key"], status="open"))
    assert run_rebuild(mfx.ctx, mfx.cfg)[0]["decisions_untraced"] == 0
    assert missing_records.MARKED in untraced.KINDS


def test_an_event_no_reader_knows_changes_nothing_else_in_the_database(mfx):
    """What code from before this kind sees: one more event row."""
    def tables():
        conn = sqlite3.connect(mfx.ctx.cache_db)
        try:
            return [x for x in conn.iterdump() if "missing_record_marked" not in x]
        finally:
            conn.close()

    before = tables()
    _post(mfx, "missing", gap=_key(mfx, "study"), status="have")
    run_rebuild(mfx.ctx, mfx.cfg)
    assert tables() == before
    once = dump_hash(mfx.ctx.cache_db)
    run_rebuild(mfx.ctx, mfx.cfg)
    assert dump_hash(mfx.ctx.cache_db) == once


@pytest.mark.parametrize("form", [{"gap": "study||nope", "status": "have"}, {"gap": "", "status": "have"}, {"status": "have"}, {"status": "bogus"}, {"status": "open"}])
def test_a_form_the_page_didnt_offer_is_refused_and_writes_nothing(mfx, form):
    form = {"gap": _key(mfx, "study")} | form if "gap" not in form and form["status"] != "have" else form
    r = _post(mfx, "missing", **form)
    assert r.status_code == 422 and "Not saved" in r.text and _marks(mfx) == []


def test_marking_doesnt_close_the_follow_up(mfx):
    _post(mfx, "missing", gap=_key(mfx, "follow_up"), status="not_needed")
    assert followups.KIND not in {ev["kind"] for _p, ev in events.read(mfx.data_root, (followups.KIND, missing_records.MARKED))}
    assert "Repeat the wrist ultrasound." in _client(mfx).get("/trends").text.split('id="not-found"')[0]


def test_a_malformed_mark_in_the_files_is_ignored(mfx):
    for bad in ({}, {"gap": "study"}, {"gap": "study", "doc_id": VISIT, "status": "have"}, {"gap": "follow_up", "doc_id": VISIT, "row_key": 3, "status": "have"},
                {"gap": ["x"], "doc_id": VISIT, "status": "have"}):
        events.append(mfx.data_root, "pa", "desktop", events.new(missing_records.MARKED, **bad))
    run_rebuild(mfx.ctx, mfx.cfg)
    assert MRI_LINE in _open_part(mfx)


# ---- the request -------------------------------------------------------------------------------------------------


def _files(fx) -> dict:
    return {p: p.read_bytes() for p in fx.base.rglob("*") if p.is_file()}


def _boxes(html: str) -> list[str]:
    return [unescape(t) for t in re.findall(r"<textarea[^>]*>\n(.*?)</textarea>", html, re.S)]


def _born(fx, value="1980-02-03"):
    path = fx.data_root / "private" / "profiles.toml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("[profiles.pa]", f"[profiles.pa]\nbirth_date = {value}", 1) if "birth_date" not in text else text, encoding="utf-8")


def test_the_request_holds_what_is_known_and_blanks_for_the_rest(mfx):
    _born(mfx)
    r = _post(mfx, "request", gap=_key(mfx, "study"))
    assert r.status_code == 200
    letter, message = _boxes(r.text)
    assert "the report of this test: MRI, left knee" in letter and "Date of the test: March 2023" in letter
    assert f"Name: {OWNER}" in letter and "Date of birth: 3 Feb 1980" in letter and "Quibble Synthetic Clinic" in letter
    assert f"Where it was done: {missing_records.BLANK}" in letter and f"To: {missing_records.BLANK}" in letter  # the record doesn't say, so it isn't guessed
    assert "1980-02-03" not in message


def test_a_detail_that_isnt_known_is_a_visible_blank(mfx):
    path = mfx.data_root / "private" / "profiles.toml"
    path.write_text("[profiles.pa]\nbirth_year = 1980\n", encoding="utf-8")
    _write(mfx, notes=[{"page": 1, "text": "Compared with the MRI of March."}], facility=None)
    run_rebuild(mfx.ctx, mfx.cfg)
    letter = _boxes(_post(mfx, "request", gap=_key(mfx, "study")).text)[0]
    b = missing_records.BLANK
    assert f"Name: {b}" in letter and f"Date of birth: {b}" in letter and f"March (year: {b})" in letter and f"from {b}." in letter
    assert "1980" not in letter and "2023" not in letter


def test_the_page_says_only_the_missing_detail_is_missing(mfx):
    key = _key(mfx, "study")
    text = _text(_post(mfx, "request", gap=key).text)
    assert "The birth date isn't in this person's profile" in text and "name isn't" not in text
    _born(mfx)
    assert "in this person's profile" not in _text(_post(mfx, "request", gap=key).text)
    (mfx.data_root / "private" / "profiles.toml").write_text("[profiles.pa]\n", encoding="utf-8")
    assert "The name and birth date aren't in this person's profile" in _text(_post(mfx, "request", gap=key).text)


def test_the_request_is_never_saved_logged_or_in_an_address(mfx, capfd, caplog):
    _born(mfx)
    key, before = _key(mfx, "study"), _files(mfx)
    caplog.set_level(0)
    r = _post(mfx, "request", gap=key)
    assert r.status_code == 200 and "location" not in r.headers and r.request.url.query == b""
    assert r.headers["cache-control"] == "no-store"
    assert _files(mfx) == before
    said = capfd.readouterr()
    assert not any(x in said.out + said.err + caplog.text for x in (OWNER, "1980-02-03", "Quibble"))
    assert "script" not in r.headers["content-security-policy"] or "'unsafe" not in r.headers["content-security-policy"]


def test_the_request_boxes_cant_be_posted_back(mfx):
    html = _post(mfx, "request", gap=_key(mfx, "study")).text
    boxes = re.findall(r"<textarea[^>]*>", html)
    assert len(boxes) == 2
    for box in boxes:
        assert "name=" not in box and "form=" not in box and 'spellcheck="false"' in box
    assert not any("<textarea" in f for f in re.findall(r"<form.*?</form>", html, re.S))


def test_the_request_has_no_get_address_and_needs_the_page(mfx):
    assert _client(mfx).get("/trends/pa/request").status_code in (404, 405)
    assert _client(mfx).post("/trends/pa/request", data={"gap": "x"}).status_code == 403  # no Origin


def test_no_agent_command_shows_the_request_or_a_mark(mfx, capsys):
    _born(mfx)
    confirm_settings(mfx)
    _post(mfx, "request", gap=_key(mfx, "study"))
    _post(mfx, "missing", gap=_key(mfx, "study"), status="asked")
    run_rebuild(mfx.ctx, mfx.cfg)
    for argv in (["query", "SELECT * FROM events"], ["query", "SELECT payload FROM events"], ["query", "SELECT * FROM documents"], ["doc", VISIT], ["context", "pa"],
                 ["brief", "show", "pa"]):
        cli.main(argv, ctx=mfx.ctx)
        got = capsys.readouterr()
        for hidden in (OWNER, "1980-02-03", "Quibble", "Request for a copy", "not_needed", '"asked"', "knee/left"):
            assert hidden not in got.out + got.err, (argv, hidden)


def test_no_command_reaches_the_marks_or_the_request():
    from pathlib import Path

    import diagnoser

    src = Path(diagnoser.__file__).parent
    users = {p.relative_to(src).as_posix() for p in src.rglob("*.py") if re.search(r"\bmissing_records\b", p.read_text(encoding="utf-8"))}
    assert users == {"untraced.py", "serve/missing.py"}


def test_a_mark_pins_no_row_by_position():
    assert missing_records.MARKED not in review_save.PIN_KINDS  # a mark never names a row by position


# ---- body scans -------------------------------------------------------------------------------------------------


def _measure(cache, doc_id, kind, name, site=None, method=None):
    cache.conn.execute("INSERT INTO measurements (doc_id, page, kind, name, site, method, withheld) VALUES (?, 1, ?, ?, ?, ?, 0)", (doc_id, kind, name, site, method))
    return cache


@pytest.mark.parametrize("line", ["DEXA scan in March 2023 showed low bone mass.", "Bone density scan 03/10/2023 reviewed."])
def test_a_stored_dxa_report_is_the_bone_density_scan_a_note_mentions(cache, line):
    assert [k for k, _ in cache.doc(NOTE, "2024-06-01", line).titles()] == ["study"]
    _measure(cache.doc(REPORT, "2023-03-10", doc_type="body_scan"), REPORT, "bone_density", "BMD", "Lumbar spine", "DXA")
    assert cache.find() == []


def test_a_body_composition_dxa_is_only_offered(cache):
    cache.doc(NOTE, "2024-06-01", "DEXA scan in March 2023 showed low bone mass.")
    _measure(cache.doc(REPORT, "2023-03-10", doc_type="body_scan"), REPORT, "body_composition", "Fat Mass", "Total Body", "DXA")
    gap, = cache.find()
    assert [d["doc_id"] for d in gap.maybe] == [REPORT]


def test_a_bod_pod_is_no_bone_density_scan_and_no_visit(cache):
    cache.doc(NOTE, "2024-06-01", "DEXA scan in March 2023 showed low bone mass.")
    _measure(cache.doc(REPORT, "2023-03-10", doc_type="body_scan"), REPORT, "body_composition", "Fat Mass", None, "Bod Pod")
    gap, = cache.find()
    assert gap.maybe == []


def test_a_cache_from_before_measurements_still_answers(cache):
    cache.conn.execute("DROP TABLE measurements")
    assert len(cache.doc(NOTE, "2024-06-01", "DEXA scan in March 2023 showed low bone mass.").find()) == 1


# ---- gut microbiome reports --------------------------------------------------------------------------------------


@pytest.mark.parametrize("line", [
    "Stool microbiome test in March 2023 showed low diversity.", "Gut microbiome testing 03/10/2023 reviewed.", "Reviewed the microbiome report from March 2023.",
    "Fecal microbiome from March 2023 showed low diversity.",
])
def test_a_microbiome_test_a_note_mentions_is_listed_until_its_report_is_held(cache, line):
    gap, = cache.doc(NOTE, "2024-06-01", line).find()
    assert (gap.kind, gap.title) == ("study", "gut microbiome report")
    _measure(cache.doc(REPORT, "2023-03-20", doc_type="lab_report"), REPORT, "microbiome", "Shannon Index")
    assert cache.find() == []


@pytest.mark.parametrize("line", [
    "We talked about the gut microbiome in March 2023.", "Fecal microbiome transplant done in March 2023.", "Vaginal microbiome test in March 2023 was normal.",
    "Consider a stool microbiome test.", "No microbiome testing was done.", "Fecal microbiota transplantation was reviewed in March 2023.",
])
def test_a_line_that_reports_no_gut_microbiome_test_lists_nothing(cache, line):
    assert cache.doc(NOTE, "2024-06-01", line).titles() == []


def test_a_microbiome_report_is_matched_by_its_sample_day_or_its_type(cache):
    cache.doc(NOTE, "2024-06-01", "Stool microbiome test 03/10/2023 showed low diversity.")
    cache.doc(REPORT, "2023-04-28", doc_type="microbiome_report")  # sequencing took seven weeks
    assert len(cache.find()) == 1
    _measure(cache, REPORT, "microbiome", "Shannon Index")
    cache.conn.execute("UPDATE measurements SET measured_at = '2023-03-10'")
    assert cache.find() == []


def test_a_held_microbiome_report_answers_an_overdue_follow_up(cache):
    cache.doc(NOTE, "2024-02-01").follow_up(NOTE, "Repeat the stool microbiome test.", "2024-08-01")
    assert cache.titles() == [("follow_up", "An answer to a follow-up")]
    _measure(cache.doc(LATER, "2024-08-10", doc_type="microbiome_report"), LATER, "microbiome", "Shannon Index")
    assert cache.titles() == []


def test_a_microbiome_report_answers_no_other_test_the_follow_up_asks_for(cache):
    cache.doc(NOTE, "2024-02-01").follow_up(NOTE, "Repeat the stool microbiome test and the colonoscopy.", "2024-08-01")
    _measure(cache.doc(LATER, "2024-08-10", doc_type="microbiome_report"), LATER, "microbiome", "Shannon Index")
    assert cache.titles() == [("follow_up", "An answer to a follow-up")]
