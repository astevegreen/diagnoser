"""The name and birth date a paper prints, against this person's and the household's. Invented people only."""

import json

import pytest

from diagnoser import review_files, review_save, review_screen, whose_paper
from diagnoser.errors import UserError
from diagnoser.whose_paper import BIRTH_DATE, FIRST_NAME, OTHER_NAME
from test_review import POST, _client, _form, _id, rfx  # noqa: F401 - the fixture

BODY = ["Ferritin 21 ng/mL 12-150", "Sodium 140 mmol/L 135-145"]


@pytest.fixture
def known(tmp_path):
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "identities.json").write_text(json.dumps({"version": 1, "profiles": {
        "pa": {"names": ["Marguerite Anne Hollowbrook", "Marguerite Fennimore"]}, "pb": {"names": ["Tobias Hollowbrook"]}}}), encoding="utf-8")
    (tmp_path / "private" / "profiles.toml").write_text(
        '[profiles.pa]\ndisplay_name = "Marguerite"\nbirth_date = 1961-04-09\n\n[profiles.pb]\ndisplay_name = "Tobias"\nbirth_date = 1958-11-23\n', encoding="utf-8")
    return whose_paper.people(tmp_path)


@pytest.mark.parametrize("lines", [
    ["Patient: Marguerite Hollowbrook"], ["Patient: HOLLOWBROOK, Marguerite A."], ["Patient Name: Hollowbrook, M."], ["Patient: M. A. Hollowbrook"],
    ["Patient: Mrs. Peggy Hollowbrook"], ["Patient: Marguerite Fennimore-Hollowbrook"], ["Patient: Márguerite Höllowbrook"], ["Patient: Marguerite Oakhurst"],
    ["Mrs Marguerite Hollowbrook", "12 Example Road"], ["Patient: Marguerite Hollowbrook", "Ordering physician: Dr. Alan Hollowbrook"],
    ["Patient: Marguerite Hollowbrook", "Emergency contact: Lydia Hollowbrook", "Date of birth: 1990-01-01"], ["Dr. Lydia Hollowbrook", "Family practice"],
    ["Patient: Marguerite Hollowbrook", "Mother: Lydia Hollowbrook", "DOB: 09.04.1961"], ["Patient: Marguerite Hollowbrook  DOB: 04/09/1961  Sex: F"],
    ["Patient information leaflet"], ["Patient was seen by Lydia Hollowbrook, RN"], ["Harborview Laboratory", "Report for our records"],
    ["Name: Ferritin panel"], ["Patient denies chest pain."]])
def test_nothing_is_said_about_a_paper_that_may_well_be_theirs(known, lines):
    assert whose_paper.look(lines + BODY, "pa", known).why == ()


@pytest.mark.parametrize(("lines", "why", "like"), [
    (["Patient: Lydia Hollowbrook", "Date of birth: 1964-08-30"], (FIRST_NAME, BIRTH_DATE), ()),  # a sister who isn't one of the household
    (["Patient: HOLLOWBROOK, Lydia"], (FIRST_NAME,), ()), (["Lydia Hollowbrook", "12 Example Road"], (FIRST_NAME,), ()),
    (["Patient: Marguerite Hollowbrook", "Date of birth: 1931-02-17"], (BIRTH_DATE,), ()),
    (["Patient: Tobias Hollowbrook"], (FIRST_NAME,), ("pb",)), (["Patient: Rufus Oakhurst"], (OTHER_NAME,), ())])
def test_another_persons_paper_is_told(known, lines, why, like):
    found = whose_paper.look(lines + BODY, "pa", known)
    assert set(found.why) == set(why) and found.like == like
    kept = json.dumps(found.staged())
    assert not any(w in kept.casefold() for w in ("hollowbrook", "lydia", "rufus", "1964", "1931"))  # nothing that names anybody


def test_the_words_shown_say_what_differs(known):
    names = {"pa": "Marguerite", "pb": "Tobias"}
    said = " ".join(whose_paper.words(whose_paper.look(["Patient: Lydia Hollowbrook", "DOB: 1964-08-30"], "pa", known).staged(), "Marguerite", names))
    assert "Marguerite" in said and "birth date" in said and "Lydia" not in said
    assert "Tobias" in " ".join(whose_paper.words(whose_paper.look(["Patient: Tobias Hollowbrook"], "pa", known).staged(), "Marguerite", names))


def _flag(fx, doc, key="ghij"):
    path = review_files.staging_path(fx.data_root, "pa", doc)
    data = json.loads(path.read_text(encoding="utf-8"))
    data[whose_paper.FIELD] = {"why": [FIRST_NAME], "like": [], "key": key}
    path.write_text(json.dumps(data), encoding="utf-8")


def test_verify_waits_for_one_choice_and_remembers_it(rfx):  # noqa: F811
    doc = _id(rfx, "letterhead")
    _flag(rfx, doc)
    page, url = _client(rfx), f"/review/pa/{doc}"
    shown = page.get(url).text
    assert shown.index('id="whose-paper"') < shown.index('id="review-form"') and "Yes, it's mine" in shown and "It's someone else's" in shown
    form = _form(review_screen.screen(rfx.data_root, "pa", doc)) | {"action": "verify"}
    r = page.post(url, data=form, headers=POST)
    assert r.status_code == 422 and 'value="mine" form="review-form">' in r.text  # nothing is picked for them
    with pytest.raises(UserError):
        review_save.verify(rfx.data_root, "pa", doc, form, "desktop")
    r = page.post(url, data=form | {"whose": "other"}, headers=POST)
    assert r.headers["location"] == f"{url}/not-mine" and not review_files.verified_path(rfx.data_root, "pa", doc).exists()
    assert page.post(url, data=form | {"whose": "mine"}, headers=POST).status_code == 303
    assert review_files.verified_path(rfx.data_root, "pa", doc).exists()
    kept = json.loads(review_files.staging_path(rfx.data_root, "pa", doc).read_text(encoding="utf-8"))
    assert whose_paper.asks(rfx.data_root, "pa", kept) is None  # opened again for a correction, it doesn't ask again
