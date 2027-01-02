"""Reading results out of a document kept as a local note (note_reading.py, serve/results.py), on synthetic data only."""

import json
import re
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from diagnoser import (
    cli, events, extract, fixtures, gates, inventory, note_reading, rebuild, review_files, review_form, review_mask,
    review_queue, review_save, review_screen, review_words, rowdrop, rowkey, transcribe, whose_paper,
)
from diagnoser.errors import GateRefused, UserError
from diagnoser.inventory import sha256_file
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from diagnoser.transcribe import FakeTranscriber

PORT = 54377
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
BUTTON = "Read results from this"
TEXT = f"""# Synthetic lab letter
Patient: {fixtures.OWNER}
Date: 2025-03-14
| TSH | 2.1 mIU/L | 0.4-4.0 |
| Ferritin | 38 ng/mL | 30-400 |
Repeat TSH in six months.
"""
REPLY = {
    "doc_type": "lab_report", "doc_date": "2025-03-15",
    "lab_results": [
        {"line": 4, "analyte": "TSH", "value": "2.1", "unit": "mIU/L", "ref_range": "0.4-4.0"},
        {"line": 5, "analyte": "Ferritin", "value": "83", "unit": "ng/mL", "ref_range": "30-400"},  # misread: marked on its row
    ],
    "notes": [{"line": 1, "section": "other", "text": "completely different words here"}],
    "follow_ups": [{"line": 6, "text": "Repeat TSH in six months.", "due_by": "09/14/2025"}],
}
FORM = {"doc_type": "letter", "doc_date": "2025-03-14", "authored_by": "provider", "note-0-text": "My own words about this letter."}


class Fake(FakeTranscriber):
    """The recorded reply, with a hook that runs while "Gemini" reads."""

    during = None

    def transcribe(self, request):
        if self.during:
            self.during()
        return super().transcribe(request)


class Doc:
    def __init__(self, fx, monkeypatch, root="pa1", profile="pa", name="letter.md", reply=REPLY, text=TEXT):
        self.fx, self.profile = fx, profile
        self.path = fx.cfg.raw_roots[root] / name
        self.path.write_text(text, encoding="utf-8", newline="\n")
        self.sha = sha256_file(self.path)
        self.id = self.sha[:16]
        inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
        assert extract.run_extract(fx.cfg, None, [self.id], text_as_note=True).staged == 1
        self.fake = Fake({self.sha: reply}, model=transcribe.DEFAULT_MODEL)
        monkeypatch.setattr(cli, "make_transcriber", lambda: self.fake)
        self.state = ServeState(ctx=fx.ctx, port=PORT, mode="real")
        self.client = TestClient(create_app(self.state), base_url=ORIGIN, follow_redirects=False)
        self.client.get("/_auth", params={"t": self.state.new_token()})
        self.url = f"/review/{profile}/{self.id}"

    @property
    def staging(self):
        return json.loads(review_files.staging_path(self.fx.data_root, self.profile, self.id).read_text(encoding="utf-8"))

    @property
    def verified(self):
        return json.loads(review_files.verified_path(self.fx.data_root, self.profile, self.id).read_text(encoding="utf-8"))

    def but_transcripts(self):
        return {k: v for k, v in self.staging.items() if k != "transcripts"}

    def verify(self, **form):
        return review_save.verify(self.fx.data_root, self.profile, self.id, FORM | form, "desktop")

    def post(self, pages="1", **form):
        """The confirm screen's button, with the author and the mark the screen holds; a clinic's when it holds none."""
        shown = dict(re.findall(r'type="hidden" name="(author|mark)" value="(\w+)"', self.client.get(f"{self.url}/results").text))
        return self.client.post(f"{self.url}/results", data={"confirm_pages": pages, "author": "provider"} | shown | form, headers=POST)

    def set_aside(self):
        return self.client.post(f"{self.url}/results/set-aside", headers=POST)

    def read(self):
        """Press the confirm screen's button and wait for the task; returns its final state."""
        r = self.post()
        assert r.status_code == 303, r.text
        for _ in range(500):
            snap = self.client.get(f"{r.headers['location']}/status").json()
            if snap["status"] != "running" and not self.state.run_lock.locked():
                return snap
            time.sleep(0.01)
        pytest.fail("the reading didn't finish")

    def screen_form(self):
        """What the review screen's Verify sends: every field as shown."""
        m = review_screen.screen(self.fx.data_root, self.profile, self.id, cfg=self.fx.cfg)
        form = {"drawn_from": m["drawn_from"]} | {f: v for f, v in m["doc"].items() if v} | ({"reading": m["reading"]["at"]} if m["reading"] else {})
        for prefix, rows in [("lab", m["labs"])] + [(g["prefix"], g["rows"]) for g in m["others"]]:
            for row in rows:
                form |= {f"{prefix}-{row['i']}-{f}": v for f, v in row["values"].items()}
                if row["drop"]:
                    form[f"{prefix}-{row['i']}-drop"] = "on"
        return form

    def cache(self, sql, *args):
        conn = sqlite3.connect(":memory:")
        rebuild.build(conn, self.fx.data_root)
        return conn.execute(sql, args).fetchall()


@pytest.fixture
def doc(fx, monkeypatch):
    return Doc(fx, monkeypatch)


# ---- where the button shows, and the confirm screen -------------------------------------------------------------
def test_the_button_shows_in_review_and_the_confirm_screen_sends_nothing(doc):
    before = doc.but_transcripts()
    assert f'href="{doc.url}/results"' in doc.client.get(doc.url).text
    page = doc.client.get(f"{doc.url}/results").text
    assert "letter.md" in page and "1 page" in page and extract.estimate(1) in page and "Gemini" in page and "$0.01 to $0.02" in page
    assert 'name="confirm_pages" value="1"' in page
    assert doc.fake.calls == [] and doc.but_transcripts() == before and not doc.state.tasks


def test_the_button_shows_for_a_verified_note_on_review_rows_and_trends(doc):
    doc.verify()
    rebuild.run_rebuild(doc.fx.ctx, doc.fx.cfg)
    for page in ("/review", f"{doc.url}/rows", "/trends?profile=pa"):
        assert f'href="{doc.url}/results"' in doc.client.get(page).text, page
    assert "stays in force" in doc.client.get(f"{doc.url}/results").text


def test_never_for_a_document_read_into_rows(fx, doc):
    fixtures.stage_review_demo(fx)
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    digital = next(p.stem for p in (fx.data_root / "verified" / "pa").glob("*.json") if not p.name.startswith("._"))
    staged = next(d for p, d in review_queue.queue(fx.data_root) if p == "pa" and d != doc.id)
    for other in (digital, staged):
        assert note_reading.held(fx.data_root, "pa", other) is None
        assert f"/review/pa/{other}/results" not in doc.client.get("/trends?profile=pa").text + doc.client.get("/review").text
        r = doc.client.post(f"/review/pa/{other}/results", data={"confirm_pages": "1", "author": "provider"}, headers=POST)
        assert r.status_code == 422 and "kept as a local note" in r.text
    assert BUTTON not in doc.client.get(f"/review/pa/{staged}").text
    assert BUTTON not in doc.client.get(f"/review/pa/{digital}/rows").text
    assert doc.fake.calls == []


@pytest.mark.parametrize("pages", ["", "0", "2", "x"])
def test_a_post_without_the_screens_page_count_sends_nothing(doc, pages):
    r = doc.post(pages)
    assert r.status_code == 422 and "Nothing was sent" in r.text and extract.estimate(1) in r.text
    assert doc.fake.calls == []


def test_gates_lock_and_demo_mode_refuse_before_sending(doc, monkeypatch):
    from diagnoser import keystore

    with doc.state.run_lock:
        assert doc.post().status_code == 409
    doc.state.mode = "fixtures"
    r = doc.post()
    assert r.status_code == 422 and "Demo mode never calls" in r.text
    doc.state.mode = "real"

    def off(ctx, cfg, *, what):
        raise GateRefused(f"{what} refused: BitLocker reports off.")

    with monkeypatch.context() as m:
        m.setattr(gates, "check_encryption", off)
        r = doc.post()
        assert r.status_code == 403 and "BitLocker" in r.text
    monkeypatch.setattr(cli, "make_transcriber", lambda: transcribe.GeminiTranscriber())
    monkeypatch.setattr(keystore, "has_gemini_key", lambda: False)
    r = doc.post()
    assert r.status_code == 422 and "key is saved yet" in r.text
    assert doc.fake.calls == [] and not doc.state.run_lock.locked() and not doc.state.tasks


# ---- a verified note --------------------------------------------------------------------------------------------
def test_a_verified_note_stays_in_force_until_verify_then_its_rows_reach_the_cache(doc):
    doc.verify()
    note = doc.verified
    snap = doc.read()
    assert snap["status"] == "completed" and "2 lab row(s)" in snap["message"] and snap["next_href"] == doc.url
    (call,) = doc.fake.calls
    assert fixtures.OWNER not in call.text and "[redacted]" in call.text
    assert doc.verified == note  # untouched
    assert doc.cache("SELECT COUNT(*) FROM lab_results WHERE doc_id = ?", doc.id) == [(0,)]
    assert doc.cache("SELECT status FROM documents WHERE doc_id = ?", doc.id) == [("verified",)]

    page = doc.client.get(doc.url).text
    assert "Results read from your note" in page and "My own words about this letter." in page and BUTTON not in page
    assert page.count("The app can miss an allergy. Compare the allergies with the paper yourself.") == 1
    assert "Gemini read the date as 15 Mar 2025" in page and "Gemini read the type as Lab report" in page
    assert f"{doc.url}/results/set-aside" in page and "Dismiss / Not a health record" not in page
    model = review_screen.screen(doc.fx.data_root, "pa", doc.id, cfg=doc.fx.cfg)
    assert model["doc"] == {"doc_type": "letter", "doc_date": "2025-03-14", "authored_by": "provider"}
    assert model["labs"][1]["checks"] and not model["labs"][0]["checks"]  # each check stays on its own row
    notes = next(g for g in model["others"] if g["table"] == "notes")["rows"]
    assert not notes[0]["checks"] and notes[1]["checks"]
    assert model["labs"][0]["date_from_doc"]  # new rows take the document's date, as in any first reading
    (fu,) = next(g for g in model["others"] if g["table"] == "follow_ups")["rows"]
    assert fu["date_read"] == "09/14/2025"

    r = doc.client.post(doc.url, data=doc.screen_form() | {"action": "verify"}, headers=POST)
    assert r.status_code == 303 and "revised" in r.headers["location"]
    assert doc.verified["revision"] == 2 and "reading" not in doc.staging
    assert [r["revision"] for r in doc.staging["revisions"]] == [1]
    first = doc.cache("SELECT analyte_raw, value_num, collected_at FROM lab_results WHERE doc_id = ? ORDER BY id", doc.id)
    assert first == [("TSH", 2.1, "2025-03-14"), ("Ferritin", 83.0, "2025-03-14")]
    assert doc.cache("SELECT COUNT(*) FROM documents WHERE sha256 = ?", doc.sha) == [(1,)]
    assert ("My own words about this letter.",) in doc.cache("SELECT text FROM notes WHERE doc_id = ?", doc.id)
    assert doc.cache("SELECT due_by FROM follow_ups WHERE doc_id = ?", doc.id) == [("2025-09-14",)]
    assert note_reading.held(doc.fx.data_root, "pa", doc.id) is None and f"{doc.url}/results" not in doc.client.get("/review").text


@pytest.mark.parametrize("by_position", [False, True])
def test_a_decision_on_the_notes_row_follows_it(doc, by_position):
    doc.verify()
    root = doc.fx.data_root
    key = {} if by_position else {"row_key": rowkey.keys(doc.verified, "notes")[0]}
    events.append(root, "pa", "desktop", events.new(rowdrop.KIND, doc_id=doc.id, table="notes", row=0, status="dropped", **key))
    doc.read()
    form = doc.screen_form()
    if by_position:
        with pytest.raises(UserError, match="by position"):
            review_save.verify(root, "pa", doc.id, form | {"note-0-drop": "on"}, "desktop")
    review_save.verify(root, "pa", doc.id, form | {"note-0-text": "Edited on the way."}, "desktop")
    assert rowdrop.dropped(root, "pa", doc.id) == {"notes": {0}}
    assert doc.cache("SELECT text FROM notes WHERE doc_id = ?", doc.id) == [("completely different words here",)]
    (event,) = [ev for _p, ev in events.read(root, (rowkey.REVISED,), "pa")]
    assert event["to"] == rowkey.stamp(doc.verified)


def test_dropping_the_carried_note_keeps_the_rows(doc):
    doc.verify()
    doc.read()
    review_save.verify(doc.fx.data_root, "pa", doc.id, doc.screen_form() | {"note-0-drop": "on"}, "desktop")
    assert [n["text"] for n in doc.verified["notes"]] == ["completely different words here"]
    assert len(doc.verified["lab_results"]) == 2


def test_setting_a_reading_aside_leaves_the_verified_note_and_reading_again_is_free(doc):
    doc.verify()
    note, before = doc.verified, doc.but_transcripts()
    doc.read()
    with pytest.raises(UserError, match="Set this reading aside"):
        review_save.dismiss(doc.fx.data_root, "pa", doc.id, "desktop")
    page = doc.client.get("/review").text
    assert f'action="{doc.url}/results/set-aside"' in page and f'action="{doc.url}/dismiss"' not in page
    r = doc.set_aside()
    assert r.status_code == 303 and r.headers["location"] == "/review?msg=reading_set_aside"
    assert "The reading is set aside" in doc.client.get(r.headers["location"]).text
    assert doc.verified == note and doc.but_transcripts() == before
    page = doc.client.get(f"{doc.url}/results").text
    assert "costs nothing" in page and extract.estimate(1) not in page
    assert doc.read()["status"] == "completed" and len(doc.fake.calls) == 1
    assert doc.set_aside().status_code == 303
    assert doc.set_aside().status_code == 422


def test_a_note_verified_without_a_staging_file_is_read_too(doc):
    doc.verify()
    review_files.staging_path(doc.fx.data_root, "pa", doc.id).unlink()  # as after a restore of verified/ alone
    assert doc.read()["status"] == "completed"
    assert doc.staging["status"] == review_words.REOPENED
    note_reading.set_aside(doc.fx.data_root, "pa", doc.id, "desktop")
    assert set(doc.staging) == {"transcripts"}
    doc.read()
    review_save.verify(doc.fx.data_root, "pa", doc.id, doc.screen_form(), "desktop")
    assert doc.verified["revision"] == 2


def test_an_open_correction_keeps_its_draft(doc):
    root = doc.fx.data_root
    doc.verify()
    review_save.reopen(root, "pa", doc.id, "desktop")
    review_form.save_draft(root, "pa", doc.id, FORM | {"note-0-text": "Typed in the correction."})
    before = doc.but_transcripts()
    assert BUTTON in doc.client.get(doc.url).text
    doc.read()
    assert doc.screen_form()["note-0-text"] == "Typed in the correction."
    assert doc.set_aside().headers["location"] == f"{doc.url}?msg=reading_set_aside"
    assert doc.but_transcripts() == before
    doc.read()
    review_save.verify(root, "pa", doc.id, doc.screen_form(), "desktop")
    assert doc.verified["notes"][0]["text"] == "Typed in the correction." and doc.verified["revision"] == 2


# ---- a note still in review --------------------------------------------------------------------------------------
def test_a_staged_note_takes_the_readings_fields_and_verifies_as_revision_1(doc):
    before = doc.but_transcripts()
    assert "Nothing counts until you verify" in doc.read()["message"]
    model = review_screen.screen(doc.fx.data_root, "pa", doc.id, cfg=doc.fx.cfg)
    assert (model["doc"]["doc_type"], model["doc"]["doc_date"], model["reopened"]) == ("lab_report", "2025-03-15", None)
    note_reading.set_aside(doc.fx.data_root, "pa", doc.id, "desktop")
    assert doc.but_transcripts() == before
    doc.read()
    ev = review_save.verify(doc.fx.data_root, "pa", doc.id, doc.screen_form() | {"authored_by": "provider"}, "desktop")
    assert ev["kind"] == "document_verified" and doc.verified["revision"] == 1
    assert doc.cache("SELECT COUNT(*) FROM lab_results WHERE doc_id = ?", doc.id) == [(2,)]


def test_a_draft_saved_while_gemini_reads_is_the_one_kept(doc):
    root = doc.fx.data_root
    draft = {"doc_type": "other", "doc_date": "", "authored_by": "self", "note-0-text": "Typed first."}
    review_form.save_draft(root, "pa", doc.id, draft)
    record = doc.staging["record"]
    doc.fake.during = lambda: review_form.save_draft(root, "pa", doc.id, draft | {"note-0-text": "Typed meanwhile."})
    doc.read()
    form = doc.screen_form()
    assert form["note-0-text"] == "Typed meanwhile." and form["authored_by"] == "self"
    assert form["doc_type"] == "lab_report" and form["doc_date"]  # an unset type or date in the draft doesn't hide what was read
    note_reading.set_aside(root, "pa", doc.id, "desktop")
    assert doc.staging["review"]["draft"]["note-0-text"] == "Typed meanwhile." and doc.staging["record"] == record


def test_a_dismissed_note_is_refused_until_restored(doc):
    review_save.dismiss(doc.fx.data_root, "pa", doc.id, "desktop")
    before = doc.staging
    r = doc.post()
    assert r.status_code == 422 and "restore it on Review first" in r.text
    assert doc.staging == before and doc.fake.calls == []
    review_save.restore(doc.fx.data_root, "pa", doc.id, "desktop")
    assert doc.read()["status"] == "completed"


def test_an_open_reading_isnt_read_or_extracted_again(doc):
    doc.read()
    before = doc.staging
    page = doc.client.get(f"{doc.url}/results").text
    assert "wait on Review" in page and 'name="confirm_pages"' not in page
    for as_note in (True, False):  # a run from the command line can't throw the note away either
        rep = extract.run_extract(doc.fx.cfg, doc.fake, [doc.id], text_as_note=as_note)
        assert not rep.staged and "wait on Review" in next(iter(rep.skipped))
    assert doc.staging == before


# ---- failures ----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("verified", [False, True])
def test_a_missing_or_changed_original_is_refused_in_plain_words(doc, verified):
    if verified:
        doc.verify()
    before = doc.staging
    doc.path.write_text(TEXT + "one more line\n", encoding="utf-8")
    page = doc.client.get(f"{doc.url}/results").text
    assert "changed since this note was made" in page and 'name="confirm_pages"' not in page
    assert doc.post().status_code == 422
    doc.path.unlink()
    for _ in range(2):
        assert "where it was last seen" in doc.client.get(f"{doc.url}/results").text
        assert doc.post().status_code == 422
        inventory.write(doc.fx.cfg, inventory.scan(doc.fx.cfg).inventory)  # and once the inventory knows it is missing
    assert doc.fake.calls == [] and doc.staging == before


@pytest.mark.parametrize("verified", [False, True])
def test_a_failed_reading_leaves_the_note(fx, monkeypatch, verified):
    doc = Doc(fx, monkeypatch, reply={"lab_results": [{"nonsense": 1}]})
    if verified:
        doc.verify()
    before = doc.but_transcripts()
    snap = doc.read()
    assert snap["status"] == "failed" and "charged once" in snap["error"] and "note is as it was" in snap["error"]
    assert "1 paper was sent or about to be sent, and may have been charged." in snap["error"] and "/sent" in str(snap["links"])
    assert doc.but_transcripts() == before and note_reading.held(fx.data_root, "pa", doc.id)
    assert "charged for this document once" in doc.client.get(f"{doc.url}/results").text

    def down():
        raise transcribe.GeminiError(503, "UNAVAILABLE")

    doc.fake.during = down
    assert doc.read()["status"] == "failed" and doc.but_transcripts() == before


@pytest.mark.parametrize("fault", [UserError("It can't be done."), RuntimeError("x")])
def test_a_note_reading_that_stops_before_sending_says_nothing_went(doc, monkeypatch, fault):
    def stops(*a, on_progress, **k):
        on_progress(1, 1, 0)
        raise fault
    monkeypatch.setattr(extract, "run_extract", stops)
    snap = doc.read()
    assert snap["status"] == "failed" and "No paper was sent this time, so nothing was charged." in snap["error"]
    assert "1 of 1 paper" in str(snap)


def test_cancelling_while_gemini_reads_leaves_the_note(doc):
    doc.verify()
    before, note = doc.but_transcripts(), doc.verified

    def cancel():
        for task in doc.state.tasks.values():
            task.cancel_event.set()

    doc.fake.during = cancel
    snap = doc.read()
    assert snap["status"] == "cancelled" and "as it was" in snap["message"]
    assert doc.but_transcripts() == before and doc.verified == note


def test_a_note_verified_meanwhile_isnt_replaced(doc):
    doc.fake.during = doc.verify
    snap = doc.read()
    assert snap["status"] == "failed" and "changed while it was being read" in snap["error"]
    assert doc.staging["status"] == "verified" and doc.verified["revision"] == 1
    doc.fake.during = None
    assert doc.read()["status"] == "completed" and len(doc.fake.calls) == 1


def test_an_event_that_cant_be_written_takes_the_reading_back(doc, monkeypatch):
    before = doc.but_transcripts()

    def full(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(events, "append", full)
    assert doc.read()["status"] == "failed" and doc.but_transcripts() == before


@pytest.mark.parametrize("correction", [False, True])
def test_a_page_opened_before_the_reading_cant_verify_its_rows(doc, correction):
    root = doc.fx.data_root
    if correction:
        doc.verify()
        review_save.reopen(root, "pa", doc.id, "desktop")
    old_page = doc.screen_form() | {"authored_by": "provider", "note-0-text": "Typed on the old page.", "action": "verify"}
    doc.read()
    r = doc.client.post(doc.url, data=old_page, headers=POST)
    assert r.status_code == 409 and "changed since you opened this page" in r.text and "Typed on the old page." in r.text
    assert "review" not in doc.staging  # nothing typed on the old rows is put on the new ones
    if correction:
        assert doc.verified["revision"] == 1
    else:
        assert not review_files.verified_path(root, "pa", doc.id).exists()
    # The document opened again carries the reading, so Verify works from there; the other way round is refused too.
    at = review_screen.screen(root, "pa", doc.id, cfg=doc.fx.cfg)["reading"]["at"]
    assert f'name="reading" value="{at}"' in doc.client.get(doc.url).text
    shown = doc.screen_form()
    note_reading.set_aside(root, "pa", doc.id, "desktop")
    with pytest.raises(UserError, match="changed since you opened this page"):
        review_save.verify(root, "pa", doc.id, shown, "desktop")
    with pytest.raises(UserError, match="changed after this page"):  # the reading's own mark still says so by itself
        review_save.verify(root, "pa", doc.id, {k: v for k, v in shown.items() if k != "drawn_from"}, "desktop")


@pytest.mark.parametrize("then", ["draft", "verify"])
def test_a_save_between_the_check_and_the_write_isnt_overwritten(doc, monkeypatch, then):
    combined = note_reading._combined

    def slow(*args):
        out = combined(*args)
        if then == "verify":
            doc.verify()
        else:
            review_form.save_draft(doc.fx.data_root, "pa", doc.id, FORM | {"note-0-text": "Typed just now."})
        return out

    monkeypatch.setattr(note_reading, "_combined", slow)
    assert doc.read()["status"] == "failed"
    if then == "verify":
        assert doc.staging["status"] == "verified" and doc.verified["revision"] == 1
    else:
        assert doc.staging["review"]["draft"]["note-0-text"] == "Typed just now." and "reading" not in doc.staging


def test_a_note_with_no_row_left_isnt_said_to_be_the_first_row(doc):
    doc.verify(**{"note-0-drop": "on"})
    doc.read()
    page = doc.client.get(doc.url).text
    assert "Results read from your note" in page and "first row under Notes" not in page


# ---- privacy and profiles ------------------------------------------------------------------------------------------
def test_masking_a_word_reaches_the_note_kept_under_the_reading(doc):
    root = doc.fx.data_root
    doc.verify(**{"note-0-text": "Seen by Zorblatt Quimby."})
    doc.read()
    review_mask.mask_and_rescrub(root, "pa", "Zorblatt Quimby", "names", "desktop")
    under = {k: v for k, v in doc.staging["reading"]["before"].items() if k != "revisions"}  # an earlier revision is kept as it was
    assert under["record"]["notes"] and "Zorblatt" not in json.dumps([doc.staging["record"], under])
    review_save.verify(root, "pa", doc.id, doc.screen_form(), "desktop")
    assert doc.verified["revision"] == 3 and "Zorblatt" not in json.dumps(doc.verified)


def test_masking_under_a_reading_keeps_the_earlier_revision_after_set_aside(doc):
    doc.verify(**{"note-0-text": "Seen by Zorblatt Quimby."})
    doc.read()
    review_mask.mask_and_rescrub(doc.fx.data_root, "pa", "Zorblatt Quimby", "names", "desktop")
    note_reading.set_aside(doc.fx.data_root, "pa", doc.id, "desktop")
    assert [r["revision"] for r in doc.staging["revisions"]] == [1] and doc.verified["revision"] == 2


def test_a_note_masked_before_the_reading_still_reads(doc):
    doc.verify(**{"note-0-text": "Seen by Zorblatt Quimby."})
    review_mask.mask_and_rescrub(doc.fx.data_root, "pa", "Zorblatt Quimby", "names", "desktop")
    assert doc.read()["status"] == "completed"  # the older revision kept in the staging file doesn't block it


def test_an_identity_in_the_note_is_refused_before_paying(doc):
    path = doc.fx.data_root / "private" / "identities.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["profiles"]["pa"]["names"].append("Synthetic lab letter")
    path.write_text(json.dumps(data), encoding="utf-8")
    r = doc.post()
    assert r.status_code == 422 and "mask it first" in r.text and doc.fake.calls == []


def test_the_two_profiles_stay_apart(fx, monkeypatch):
    owners = inventory.root_owners(fx.data_root)
    root = next(r for r in fx.cfg.raw_roots if owners.get(r) == ["pb"])
    a = Doc(fx, monkeypatch)
    b = Doc(fx, monkeypatch, root=root, profile="pb", name="other.md", text=TEXT.replace("38", "39").replace(fixtures.OWNER, fixtures.SPOUSE))
    a.verify()
    b.verify()
    wrong = b.client.post(f"/review/pa/{b.id}/results", data={"confirm_pages": "1", "author": "provider"}, headers=POST)
    assert wrong.status_code == 422 and b.fake.calls == []
    b.read()
    review_save.verify(fx.data_root, "pb", b.id, b.screen_form(), "desktop")
    assert note_reading.held(fx.data_root, "pa", a.id).status == "verified" and a.verified["revision"] == 1
    rows = b.cache("SELECT DISTINCT p.token FROM lab_results r JOIN documents d USING (doc_id) JOIN profiles p ON p.profile_id = d.profile_id "
                   "WHERE d.doc_id IN (?, ?)", a.id, b.id)
    assert rows == [("pb",)]


def test_no_command_reads_a_verified_note_for_results(doc, run):
    doc.verify()
    _code, out, err = run(doc.fx.ctx, "extract", doc.id)
    assert "already verified" in out + err and doc.fake.calls == []


def test_the_demo_holds_a_note_to_read(tmp_path, bitlocker):
    fx = fixtures.demo_fixtures(tmp_path)
    (item,) = note_reading.verified_notes(fx.data_root)
    assert item["profile"] == "pa" and item["filename"] == fixtures.DEMO_NOTE
    note_reading.source(fx.cfg, "pa", item["doc_id"])


# ---- a note that may be somebody else's ---------------------------------------------------------------------------
def _doubted(doc):
    path = review_files.staging_path(doc.fx.data_root, "pa", doc.id)
    path.write_text(json.dumps(doc.staging | {whose_paper.FIELD: {"why": [whose_paper.OTHER_NAME], "like": ["pb"], "key": "ghij"}}), encoding="utf-8")


def test_a_note_that_may_be_somebody_elses_isnt_sent_before_the_answer(doc):
    _doubted(doc)
    page = doc.client.get(f"{doc.url}/results").text
    assert "may be somebody else" in page and f'href="{doc.url}#whose-paper"' in page and 'name="confirm_pages"' not in page
    r = doc.client.post(f"{doc.url}/results", data={"confirm_pages": "1", "author": "provider"}, headers=POST)
    assert r.status_code == 422 and doc.fake.calls == [] and not doc.state.tasks
    assert 'id="whose-paper"' in doc.client.get(doc.url).text


def test_yes_its_mine_lets_the_note_be_read_from_a_saved_draft(doc):
    _doubted(doc)
    form = doc.screen_form() | {"authored_by": "provider", "whose": "mine"}
    assert doc.client.post(doc.url, data=form | {"action": "draft"}, headers=POST).status_code == 303
    assert doc.read()["status"] == "completed" and len(doc.fake.calls) == 1
    page = doc.client.get(doc.url).text
    assert re.search(r'value="mine" form="review-form" checked', page)  # the answer is still picked, to be saved with Verify
    assert doc.client.post(doc.url, data=doc.screen_form() | {"action": "verify", "authored_by": "provider", "whose": "mine"}, headers=POST).status_code == 303
    assert len(doc.verified["lab_results"]) == 2


def test_a_note_verified_as_theirs_is_read_and_not_asked_about_again(doc, monkeypatch):
    _doubted(doc)
    doc.verify(whose="mine")
    found = whose_paper.Found((whose_paper.OTHER_NAME,), ("pb",), key="ghij")
    monkeypatch.setattr(whose_paper, "look", lambda *a, **k: found)
    assert doc.read()["status"] == "completed"
    assert 'id="whose-paper"' not in doc.client.get(doc.url).text
