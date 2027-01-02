"""A Review page whose document changed since it was opened is refused: its row numbers may stand for other rows."""

from __future__ import annotations

import html
import json
import re

import pytest

from diagnoser import paths, review_files, review_form, review_mask, review_save
from diagnoser.errors import UserError
from test_date_order import reports  # noqa: F401  (a fixture)
from test_trust_consumers import POST, _client


def _fields(page: str) -> dict[str, str]:
    """What a browser posts from the page's own form, before anything is typed."""
    form = page.split('<form method="post" action="/review/pa/', 1)[1]
    form = form.split("</form>", 1)[0]
    out = {}
    for tag in re.findall(r"<input[^>]*>", form):
        at = dict(re.findall(r'([a-z-]+)="([^"]*)"', tag))
        if "name" in at and (at.get("type") not in ("checkbox", "radio") or re.search(r"\schecked[\s>]", tag)):
            out[at["name"]] = html.unescape(at.get("value", ""))
    for name, body in re.findall(r'<select name="([^"]+)"[^>]*>(.*?)</select>', form, re.S):
        picked = re.search(r'<option value="([^"]*)" selected', body) or re.search(r'<option value="([^"]*)"', body)
        out[name] = html.unescape(picked.group(1)) if picked else ""
    for name, body in re.findall(r'<textarea[^>]*name="([^"]+)"[^>]*>(.*?)</textarea>', form, re.S):
        out[name] = html.unescape(body)
    return out


class Tab:
    """One browser tab on one document."""

    def __init__(self, r, doc):
        self.url, (_state, self.client) = f"/review/pa/{doc}", _client(r.fx)
        self.open()

    def open(self):
        got = self.client.get(self.url)
        assert got.status_code == 200
        self.form = _fields(got.text)

    def press(self, action, **typed):
        got = self.client.post(self.url, data=self.form | typed | {"action": action}, headers=POST)
        if got.status_code == 303 and got.headers["location"].startswith(self.url):
            self.open()
        return got


@pytest.fixture
def doc(reports):  # noqa: F811
    """A staged report of three rows, read before its first row's name was put on the privacy list."""
    reports.doc = reports.add("03/14/2025")
    path = review_files.staging_path(reports.root, "pa", reports.doc)
    staging = reports.staged(reports.doc)
    staging["record"]["lab_results"].insert(0, staging["record"]["lab_results"][0] | {"analyte_raw": "Zebulon", "value_raw": "7", "value_num": 7.0})
    path.write_text(json.dumps(staging), encoding="utf-8")
    return reports


def _correcting(doc) -> None:
    """Verify the report and open it for a correction."""
    tab = Tab(doc, doc.doc)
    assert tab.press("verify").status_code == 303
    review_save.reopen(doc.root, "pa", doc.doc, "desktop")


def _files(r) -> dict:
    return {p: p.read_bytes() for d in ("staging", "verified", "events", "private") for p in sorted((r.root / d).rglob("*")) if p.is_file()}


ACTIONS = ["verify", "draft", "apply_date", "read_day_first", "read_month_first"]


@pytest.mark.parametrize("action", ACTIONS)
def test_a_page_left_open_while_a_row_is_masked_away_is_refused(doc, action):
    """Row 1 was Glucose when the page was drawn; once Zebulon is gone it is Sodium."""
    _correcting(doc)
    old = Tab(doc, doc.doc)
    assert old.form["lab-1-value_raw"] == "91"
    review_mask.mask_and_rescrub(doc.root, "pa", "Zebulon", "names", "desktop")
    assert [r["analyte_raw"] for r in doc.staged(doc.doc)["record"]["lab_results"]] == ["Glucose", "Sodium"]
    before = _files(doc)
    got = old.press(action, **{"lab-1-value_raw": "92.5"})
    assert _files(doc) == before
    assert got.status_code == 409 and "This document changed since you opened this page" in got.text
    assert 'value="92.5"' in got.text  # what was typed is there to copy
    assert "Open the document as it is now" in got.text and 'value="verify"' not in got.text


def test_verifying_from_an_old_page_puts_no_value_on_another_row(doc):
    """The first row is dropped in a correction made in another tab, and the document opened once more."""
    _correcting(doc)
    old, other = Tab(doc, doc.doc), Tab(doc, doc.doc)
    assert other.press("verify", **{"lab-0-drop": "on"}).status_code == 303
    review_save.reopen(doc.root, "pa", doc.doc, "desktop")
    got = old.press("verify")
    now = doc.verified(doc.doc)["lab_results"]
    assert [(r["analyte_raw"], r["value_raw"]) for r in now] == [("Glucose", "91"), ("Sodium", "140")]
    assert got.status_code == 409


def test_a_document_read_again_since_is_refused(doc):
    old = Tab(doc, doc.doc)
    staging = doc.staged(doc.doc)
    staging["record"]["lab_results"].pop(0)
    review_files.staging_path(doc.root, "pa", doc.doc).write_text(json.dumps(staging), encoding="utf-8")
    assert old.press("draft").status_code == 409 and "review" not in doc.staged(doc.doc)


def test_a_form_that_says_no_record_is_refused(doc):
    tab = Tab(doc, doc.doc)
    before = _files(doc)
    for sent in (None, "", "0" * 16):
        tab.form.pop("drawn_from", None)
        if sent is not None:
            tab.form["drawn_from"] = sent
        for action in (*ACTIONS, ""):
            assert tab.press(action).status_code == 409
    assert tab.client.post(f"{tab.url}/mask", data={"term": "Zebulon", "field": "names"}, headers=POST).status_code == 409
    assert _files(doc) == before


def test_a_refused_page_stays_refused_and_keeps_what_was_typed(doc):
    old = Tab(doc, doc.doc)
    review_mask.mask_and_rescrub(doc.root, "pa", "Zebulon", "names", "desktop")
    first = old.press("draft", **{"lab-1-value_raw": "92.5", "lab-new0-analyte_raw": "Iron", "doc_date": "2025-03-15"})
    form = _fields(first.text)
    assert (form["lab-1-value_raw"], form["doc_date"], form["drawn_from"]) == ("92.5", "2025-03-15", old.form["drawn_from"])
    assert old.client.post(old.url, data=form | {"action": "draft"}, headers=POST).status_code == 409


def test_masking_from_an_old_page_is_refused_and_keeps_the_text(doc):
    old = Tab(doc, doc.doc)
    review_mask.mask_and_rescrub(doc.root, "pa", "Zebulon", "names", "desktop")
    before = _files(doc)
    got = old.client.post(f"{old.url}/mask", data={"term": "Quorvane", "field": "addresses", "drawn_from": old.form["drawn_from"]}, headers=POST)
    assert got.status_code == 409 and _files(doc) == before
    assert 'value="Quorvane"' in got.text and '<option value="addresses" selected>' in got.text
    now = _fields(got.text)["drawn_from"]
    assert old.client.post(f"{old.url}/mask", data={"term": "Quorvane", "field": "addresses", "drawn_from": now}, headers=POST).status_code == 303


def test_ordinary_use_is_never_refused(doc):
    tab = Tab(doc, doc.doc)
    assert tab.press("draft", **{"lab-1-value_raw": "92"}).status_code == 303
    assert tab.form["lab-1-value_raw"] == "92"
    kept = dict(tab.form)
    assert tab.press("draft").status_code == 303
    tab.form = kept  # the Back button: a page of the same record
    assert tab.press("draft").status_code == 303
    failed = tab.press("verify", doc_date="soon")
    assert failed.status_code == 422
    tab.form = _fields(failed.text) | {"doc_date": "2025-03-14"}  # corrected on the page that said what was wrong
    assert tab.press("verify", **{"over-lab-1": "typed:92"}).status_code == 303
    review_save.reopen(doc.root, "pa", doc.doc, "desktop")
    tab.open()
    assert tab.press("draft", **{"lab-2-value_raw": "141"}).status_code == 303
    assert tab.press("verify", **{"over-lab-2": "typed:141"}).status_code == 303
    assert [r["value_raw"] for r in doc.verified(doc.doc)["lab_results"]] == ["7", "92", "141"]


def test_the_date_order_switch_and_back_in_one_tab(reports):  # noqa: F811
    tab = Tab(reports, reports.add())
    for order in ("read_day_first", "read_month_first", "read_day_first"):
        assert tab.press(order).status_code == 303
    assert tab.press("draft").status_code == 303 and tab.press("verify").status_code == 303


def test_a_document_opened_from_its_verified_file_alone_can_be_saved(reports):  # noqa: F811
    """Nothing is staged when the page is drawn; the first save writes the staging file, the second goes by it."""
    reports.verify(reports.add("2025-03-01"))
    doc = reports.add("03/14/2025")
    assert reports.verified(doc)["reading"]
    review_files.staging_path(reports.root, "pa", doc).unlink()
    tab = Tab(reports, doc)
    assert tab.press("draft").status_code == 303 and tab.press("draft").status_code == 303 and tab.press("verify").status_code == 303


def test_a_document_verified_meanwhile_still_says_so(doc):
    old = Tab(doc, doc.doc)
    assert Tab(doc, doc.doc).press("verify").status_code == 303
    got = old.press("verify")
    assert got.status_code == 422 and "is already verified" in got.text


def test_dismissing_needs_no_record(doc):
    old = Tab(doc, doc.doc)
    old.form.pop("drawn_from")
    assert old.press("dismiss").status_code == 303


def test_the_rows_page_needs_the_rows_own_name(doc):
    assert Tab(doc, doc.doc).press("verify").status_code == 303
    _state, client = _client(doc.fx)
    url = f"/review/pa/{doc.doc}/rows"
    for key in ({}, {"row_key": "1-00000000.0000000000000000.0"}):
        got = client.post(url, data={"action": "drop", "table": "lab_results", "row": "0"} | key, headers=POST)
        assert got.status_code == 422 and "this document changed since you opened the page" in html.unescape(got.text)


@pytest.mark.parametrize("failing", [1, 2, 3])
@pytest.mark.parametrize("action", ACTIONS)
def test_a_file_that_cant_be_read_for_a_moment_lets_no_old_page_through(doc, monkeypatch, action, failing):
    """Drive or a virus scanner holds the file for the first reads of the request: each later one judges the page too."""
    _correcting(doc)
    old, other = Tab(doc, doc.doc), Tab(doc, doc.doc)
    assert other.press("verify", **{"lab-0-drop": "on"}).status_code == 303
    review_save.reopen(doc.root, "pa", doc.doc, "desktop")
    before, real, reads = [doc.verified(doc.doc), doc.staged(doc.doc)], review_files.load, []

    def held(*a):
        reads.append(a)
        if len(reads) <= failing:
            raise UserError("document isn't staged")
        return real(*a)

    monkeypatch.setattr(review_mask, "load", held)
    monkeypatch.setattr(review_files, "load", held)
    got = old.press(action, **{"lab-1-value_raw": "92.5"})
    assert got.status_code in (409, 422) and 'value="92.5"' in got.text
    assert [doc.verified(doc.doc), doc.staged(doc.doc)] == before
    monkeypatch.setattr(review_mask, "load", real)
    monkeypatch.setattr(review_files, "load", real)
    assert _fields(got.text)["drawn_from"] == old.form["drawn_from"]  # so the page shown is refused as well


@pytest.mark.parametrize("action", ["draft", "verify"])
def test_a_save_that_failed_on_a_locked_file_works_when_tried_again(doc, monkeypatch, action):
    tab, real = Tab(doc, doc.doc), paths.atomic_write_text

    def locked(*a):
        raise PermissionError(13, "locked")

    monkeypatch.setattr(review_save, "atomic_write_text", locked)
    monkeypatch.setattr(review_form, "atomic_write_text", locked)
    keep = {"over-lab-1": "typed:92.5"}
    got = tab.press(action, **{"lab-1-value_raw": "92.5"} | keep)
    assert got.status_code == 422 and 'value="92.5"' in got.text
    monkeypatch.setattr(review_save, "atomic_write_text", real)
    monkeypatch.setattr(review_form, "atomic_write_text", real)
    tab.form = _fields(got.text)
    assert tab.press(action, **keep).status_code == 303


def test_a_refused_page_says_what_its_fields_cant_hold(doc):
    url, client = f"/review/pa/{doc.doc}", _client(doc.fx)[1]
    ticked = html.unescape(client.post(url, data={"action": "verify", "lab-1-drop": "on", "lab-4-drop": "on"}, headers=POST).text)
    assert "You had ticked Drop for result 2, 5 of the table" in ticked and 'name="lab-1-value_raw"' not in ticked
    got = client.post(url, data={"action": "apply_date", "picked_doc_date": "2025-03-14"}, headers=POST).text
    assert "You had picked 14 Mar 2025 as the date for all rows." in got
