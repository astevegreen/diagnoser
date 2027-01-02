"""A value typed over one that stands on the paper is asked about once; a real correction isn't. Synthetic papers only."""

import json

import pytest

from diagnoser import review_files, review_save, review_screen, typed_over
from diagnoser.errors import UserError
from test_review import POST, _client, _form, _id, rfx  # noqa: F401 - the fixture

LINES = ["Collected 2026-03-12", "Ferritin 21 ng/mL 12 - 150", "Glucose 95 88 mg/dL 70-99", "HIV antibody Negative", "Vitamin D", "31 ng/mL", "Sodium 1,140 L"]


@pytest.mark.parametrize(("name", "value", "ref", "shown"), [
    ("Ferritin", "21", "12 - 150", True), ("Ferritin", "21.0", "12 - 150", True), ("Ferritin", "12", "12 - 150", False),
    ("Ferritin", "95", "", False), ("Glucose", "88", "70-99", True), ("Glucose", "70", "", False), ("HIV antibody", "negative", "", True),
    ("HIV antibody", "positive", "", False), ("Vitamin D", "31", "", True), ("Sodium", "1140", "", True), ("Potassium", "21", "", False)])
def test_what_a_line_of_the_paper_shows(name, value, ref, shown):
    assert typed_over.on_paper(LINES, name, value, ref) is shown


def _staging(checks=(), **row):
    return {"record": {"source_kind": "scanned", "lab_results": [{"analyte_raw": "Ferritin", "value_raw": "21", "page": 1} | row]}, "checks": list(checks)}


def test_a_scan_goes_by_the_checks_made_when_it_was_read():
    form = {"lab-0-value_raw": "12"}
    (q,) = typed_over.questions(_staging(), form)
    assert (q["name"], q["read"], q["typed"], q["said"]) == ("Ferritin", "21", "12", "")
    doubt = [{"table": "lab_results", "index": 0, "page": 1, "kind": "engines_disagree"}]
    assert typed_over.questions(_staging(doubt), form) == []  # the page itself was unsure of the 21
    assert typed_over.questions(_staging(), form, reopened=True) == []
    assert typed_over.questions(_staging(), form | {"lab-0-drop": "on"}) == []
    assert typed_over.questions(_staging(), {"lab-0-value_raw": " 21.0 "}) == typed_over.questions(_staging(), {}) == []


def _paper(fx):
    """The letterhead panel, its page and a row of it whose value stands on the page."""
    doc = _id(fx, "letterhead")
    m = review_screen.screen(fx.data_root, "pa", doc)
    row = next(lab for lab in m["labs"] if lab["values"]["analyte_raw"] == "Creatinine")
    return doc, m, row["i"], row["values"]["value_raw"]


def test_verify_asks_once_and_saves_what_was_picked(rfx):  # noqa: F811
    doc, m, i, read = _paper(rfx)
    page, url = _client(rfx), f"/review/pa/{doc}"
    form = _form(m, **{f"lab-{i}-value_raw": "0.89"}) | {"action": "verify"}
    r = page.post(url, data=form, headers=POST)
    assert r.status_code == 422 and not review_files.verified_path(rfx.data_root, "pa", doc).exists()
    box = r.text[r.text.index('id="typed-over"'):]
    assert f"The paper seems to say {read}. You typed 0.89." in box and "Keep 0.89, as I typed it" in box and f"Use {read}, as the paper says" in box
    assert 'value="0.89"' in r.text  # what was typed is still in the field
    assert "You typed 0.89." in page.get(url).text  # and the question is there when the draft is opened again
    r = page.post(url, data=form | {f"over-lab-{i}": "typed:0.88"}, headers=POST)
    assert r.status_code == 422  # an answer about another value is no answer to this one
    assert page.post(url, data=form | {f"over-lab-{i}": "typed:0.89"}, headers=POST).status_code == 303
    assert _saved(rfx, doc) == "0.89"


def _saved(fx, doc):
    rec = json.loads(review_files.verified_path(fx.data_root, "pa", doc).read_text(encoding="utf-8"))
    return next(r["value_raw"] for r in rec["lab_results"] if r["analyte_raw"] == "Creatinine")


def test_the_papers_value_can_be_taken_back(rfx):  # noqa: F811
    doc, m, i, read = _paper(rfx)
    form = _form(m, **{f"lab-{i}-value_raw": "0.89"})
    with pytest.raises(UserError, match="isn't the one the paper seems to show"):
        review_save.verify(rfx.data_root, "pa", doc, form, "desktop", cfg=rfx.cfg)
    review_save.verify(rfx.data_root, "pa", doc, form | {f"over-lab-{i}": "paper:0.89"}, "desktop", cfg=rfx.cfg)
    assert _saved(rfx, doc) == read


def test_a_value_the_paper_shows_is_saved_without_a_question(rfx):  # noqa: F811
    """AST and ALT were read the wrong way round: typing them as printed asks nothing."""
    doc, m, _, _ = _paper(rfx)
    review_save.verify(rfx.data_root, "pa", doc, _form(m, **{"lab-0-value_raw": "31", "lab-1-value_raw": "44"}), "desktop", cfg=rfx.cfg)
    assert review_files.verified_path(rfx.data_root, "pa", doc).exists()
