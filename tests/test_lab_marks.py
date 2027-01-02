"""The lab's own marks (lab_marks.py): repeated after Verify and on Home in the owner's words, never worked out. Synthetic papers only."""

import html
import json
import re

import pytest

from diagnoser import events, lab_marks, not_mine, review_save, review_screen, review_trust, rowdrop, rowkey
from test_auto_read_lifecycle import _auto_pair, _lab, _qualify, _reviewed_seed
from test_review import POST, _client, _form, _id, rfx  # noqa: F401 - the fixture

A, B = "a100000000000001", "a100000000000002"
SAID = "The lab marked {} results on this paper as high or low. Ask your doctor's office about them."
SAID_ONE = "The lab marked 1 result on this paper as high or low. Ask your doctor's office about it."
OTHER = 'The lab put another mark, such as "abnormal", on {} results on this paper. Ask your doctor\'s office about them.'
OTHER_ONE = 'The lab put another mark, such as "abnormal", on 1 result on this paper. Ask your doctor\'s office about it.'


def _write(fx, doc_id, *flags, day="2026-02-03", profile="pa", kind="digital", **more):
    rows = [{"page": 1, "analyte_raw": f"Test {i}", "value_raw": str(i + 1), "value_num": i + 1, "flag": f} for i, f in enumerate(flags)]
    rec = {"doc_id": doc_id, "source_kind": kind, "doc_type": "lab_report", "doc_date": day, "pages": 1, "revision": 1, "machine": "desktop",
           "verified_at": "2026-03-01T00:00:00Z", "lab_results": rows, **more}
    path = fx.data_root / "verified" / profile / f"{doc_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rec), encoding="utf-8")
    return rec


@pytest.fixture
def bare(fx):
    """The demo without its own checked papers."""
    for path in (fx.data_root / "verified").glob("*/*.json"):
        path.unlink()
    return fx


def _marks(fx, profile="pa"):
    return lab_marks.load(fx.data_root, profile, auto_read=True)


def _texts(fx, profile="pa"):
    return [(p.doc_id, p.text) for p in _marks(fx, profile).waiting]


def _block(page: str) -> str:
    """Home's section, or the after-Verify banner, in words."""
    found = re.search(r'<section[^>]*id="lab-marks".*?</section>|<div class="banner info lab-marked">.*?</div>', page, re.S)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", found.group(0))).split()) if found else ""


def _forms(page: str, profile="pa") -> list[dict]:
    """The fields of each form that posts to the marks route."""
    out = []
    for form in re.findall(rf'<form method="post" action="/lab-marks/{profile}".*?</form>', page, re.S):
        fields: dict = {}
        for k, v in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', form):
            fields.setdefault(k, []).append(html.unescape(v))
        out.append(fields)
    return out


# ---- what counts -------------------------------------------------------------------


@pytest.mark.parametrize("flag, way", [
    ("H", "high"), ("HH", "high"), ("h*", "high"), ("High", "high"), ("Critical High", "high"), ("CRITICALLY-HIGH", "high"), ("H (critical)", "high"),
    ("HI", "high"), ("Hi", "high"), ("LO", "low"), ("↑", "high"), ("▲", "high"), ("↑↑", "high"), ("↓", "low"), ("▼", "low"), ("H ↑", "high"), ("12↓", None),
    ("H A", "high"), ("A H", "high"), ("H, A", "high"), ("H C", "high"), ("L A", "low"), ("Above normal", "high"), ("Above high normal", "high"),
    ("Below low normal", "low"), ("Below normal", "low"), ("Above upper panic limits", "high"), ("Below lower panic limits", "low"),
    ("HIGH OUT OF RANGE", "high"), ("Low, out of range", "low"), ("Abnormal high", "high"), ("L", "low"), ("LL", "low"), ("low", "low"), ("Very low", "low"), ("[L]", "low"),
    ("A", None), ("AA", None), ("Abnormal", None), ("*", None), ("Critical", None), ("C", None), ("Positive", None), ("N", None), ("Normal", None), ("", None),
    (None, None), ("High normal", None), ("High risk", None), ("not high", None), ("H/L", None), ("!", None), ("LOW-RISK", None), (5, None),
    ("Low normal", None), ("Above low normal", None), ("Below high normal", None), ("Out of range", None), ("↑↓", None), ("A C", None), ("Hi risk", None), ("△", None), ("▽", None),
    # rarer marks that say a direction (follow-ups, 26 Dec 2026), and some whose direction stays unclear
    ("HHH", "high"), ("LLL", "low"), ("Out of range high", "high"), ("Out of range low", "low"), ("Below reference", "low"), ("Above reference", "high"),
    ("Elevated", "high"), ("Very elevated", "high"), ("\uff28", "high"), ("\uff2c\uff2c", "low"), ("\uff28\uff29\uff27\uff28", "high"),
    ("HLH", None), ("Elevated risk", None), ("Out of range", None), ("Out of range high low", None), ("Below reference low", None), ("\uff28/\uff2c", None),
])
def test_only_a_printed_mark_with_a_direction_counts_as_high_or_low(flag, way):
    assert lab_marks.way(flag) == way
    assert not (way and lab_marks.other(flag))  # never counted twice


@pytest.mark.parametrize("flag, counts", [
    *((f, True) for f in ("A", "AA", "abnormal", "ABNORMAL", "Critical", "C", "*", "!", "Positive", "Detected", "High risk", "Out of range", "H/L", "(A)", "See note")),
    *((f, False) for f in ("", None, 5, ".", " (.) ", "N", "Normal", "Negative", "NEG", "WNL", "within range", "H", "Low", "↑",
                           "Normal range", "Not abnormal", "None detected", "Unremarkable", "N/A", "None", "-", "\u2013", "Final",
                           "Normal limits", "Not reactive", "No abnormality detected", "Final result")),
])
def test_any_other_mark_counts_unless_it_plainly_means_normal(flag, counts):
    assert lab_marks.other(flag) is counts


def test_the_page_says_what_it_doesnt_count(bare):
    _write(bare, A, "H", "A", "▲")
    page = html.unescape(_client(bare).get("/lab-marks?profile=pa").text)
    assert f"{SAID.format(2)} {OTHER_ONE}" in page and "A mark that says the result is normal or negative isn't counted, nor is one that says nothing" in page
    assert "gut bacteria, breath, lung and bone density tests aren't counted" in page and "has them all" not in page


def test_the_sentence_is_the_owners_word_for_word():
    assert lab_marks.sentence(3) == SAID.format(3) and lab_marks.sentence(1) == SAID_ONE
    assert lab_marks.other_sentence(2) == OTHER.format(2) and lab_marks.other_sentence(1) == OTHER_ONE


def test_a_result_outside_its_range_without_a_mark_isnt_counted(bare):
    rec = _write(bare, A, None, "N")
    rec["lab_results"][0] |= {"ref_low": 10, "ref_high": 20, "ref_text": "10-20"}  # 1 is below it
    (bare.data_root / "verified" / "pa" / f"{A}.json").write_text(json.dumps(rec), encoding="utf-8")
    assert _texts(bare) == []


def test_a_note_of_the_persons_own_a_table_and_a_download_have_no_paper_the_lab_marked(bare):
    _write(bare, "a100000000000003", "H", kind="text", authored_by="self", pages=None)
    _write(bare, "a100000000000004", "H", kind="text", authored_by="ai", pages=None)
    _write(bare, "a100000000000005", "H", kind="tabular", pages=None)
    _write(bare, "a100000000000006", "H", kind="fhir", pages=None)
    _write(bare, A, "H", kind="scan", authored_by="provider")
    assert _texts(bare) == [(A, SAID_ONE)]


def test_an_automatically_read_result_counts_once_nothing_holds_it(bare):
    root = bare.data_root
    _reviewed_seed(root)
    _qualify(root)
    doc = "00000000aaaabbbb"
    held = _lab("Glucose", 120.0) | {"flag": "H"}
    _auto_pair(root, doc, labs=[_lab("Sodium", 150.0, low=136.0, high=145.0) | {"flag": "H"}, held | {"ref_low": None, "ref_high": None}])
    tiers = review_trust.row_marks(root, "pa", doc, json.loads((root / "verified" / "pa" / f"{doc}.json").read_text(encoding="utf-8")), auto_read=True)
    assert [m == "Waiting in Review" for m in tiers["lab_results"]] == [False, True]
    assert _texts(bare) == [(doc, SAID_ONE)]
    assert lab_marks.load(root, "pa", auto_read=False).papers == ()  # with automatic reading off, all of it waits in Review


# ---- after Verify ------------------------------------------------------------------


def _checked(fx, *flags):
    """The demo's letterhead panel checked on the page with these marks on its first results; (its id, where Verify led)."""
    doc = _id(fx, "letterhead")
    c = _client(fx)
    form = _form(review_screen.screen(fx.data_root, "pa", doc)) | {f"lab-{i}-flag": f for i, f in enumerate(flags)}
    r = c.post(f"/review/pa/{doc}", data=form | {"action": "verify"}, headers=POST)
    assert r.status_code == 303, r.text
    return doc, c, r.headers["location"]


def _follow(c, url):
    while (r := c.get(url)).status_code == 303:
        url = r.headers["location"]
    return r.text


def test_after_verify_the_next_page_says_what_the_lab_marked(rfx):  # noqa: F811
    doc, c, to = _checked(rfx, "H", "L", "HH", "A")
    assert to == f"/review/next?msg=verified&marks=pa/{doc}&charts=pa/{doc}"
    page = _follow(c, to)
    said = _block(page)
    assert f"{SAID.format(3)} {OTHER_ONE}" in said and said.startswith("The paper you just checked: Lab panel of ")  # the page shows the next paper
    assert f'href="/review/pa/{doc}/rows"' in page


def test_after_verify_a_paper_with_only_other_marks_gets_their_sentence_alone(rfx):  # noqa: F811
    doc, c, to = _checked(rfx, "", "A", "*")
    said = _block(_follow(c, to))
    assert f"&marks=pa/{doc}" in to and OTHER.format(2) in said and "high or low" not in said


def test_after_verify_nothing_is_said_when_the_lab_marked_nothing(rfx):  # noqa: F811
    doc, c, to = _checked(rfx, "", "N", "Normal")
    assert to == f"/review/next?msg=verified&charts=pa/{doc}" and _block(_follow(c, to)) == ""


def test_the_mark_a_person_corrected_is_the_one_that_counts(rfx):  # noqa: F811
    doc, c, _to = _checked(rfx, "H", "H")
    root = rfx.data_root
    review_save.reopen(root, "pa", doc, "desktop")
    assert dict(_texts(rfx))[doc] == SAID.format(2)  # what was checked stands until the correction is saved
    model = review_screen.screen(root, "pa", doc)
    r = c.post(f"/review/pa/{doc}", data=_form(model) | {"lab-0-flag": "", "action": "verify"}, headers=POST)
    assert f"marks=pa/{doc}" in r.headers["location"] and SAID_ONE in _block(_follow(c, r.headers["location"]))
    assert dict(_texts(rfx))[doc] == SAID_ONE


@pytest.mark.parametrize("url", ["/review", "/review/next"])
def test_an_address_made_up_by_hand_says_nothing(rfx, url):  # noqa: F811
    assert _block(_follow(_client(rfx), f"{url}?msg=verified&marks=pa/<script>")) == ""
    assert _block(_follow(_client(rfx), f"{url}?msg=verified&marks=pa/ffffffffffffffff")) == ""


# ---- Home ------------------------------------------------------------------------------


def _many(fx, n):
    for i in range(n):
        _write(fx, f"a2000000000000{i:02d}", "H", day=f"2025-{i + 1:02d}-10")


def test_home_names_the_newest_three_and_links_to_the_rest(bare):
    _many(bare, 9)
    _write(bare, A, "H", "L", day=None)
    page = _client(bare).get("/?profile=pa").text
    said = _block(page)
    assert [f"Lab report of 10 {m} 2025" in said for m in ("Sep", "Aug", "Jul", "Jun")] == [True, True, True, False]
    assert said.index("Sep") < said.index("Aug") and "7 more papers with marked results" in said and said.count(SAID_ONE) == 3
    assert '/review/pa/a200000000000008/rows"' in page and '/lab-marks?profile=pa"' in page
    every = _client(bare).get("/lab-marks?profile=pa").text
    assert every.count("See the results</a>") == 10 and SAID.format(2) in html.unescape(every)
    assert every.rindex("See the results</a>") > every.index(A)  # the one without a date is the last


def test_a_paper_stays_on_home_until_the_person_has_seen_it_and_undo_brings_it_back(bare):
    _write(bare, A, "H")
    _write(bare, B, "L", day="2026-01-01")
    c = _client(bare)
    form = _forms(c.get("/?profile=pa").text)[0]
    assert form["paper"][0].startswith(A) and form["from"] == ["home"]
    to = c.post("/lab-marks/pa", data=form, headers=POST).headers["location"]
    assert to.endswith("#lab-marks") and [d for d, _t in _texts(bare)] == [B]
    page = c.get(to).text
    assert "Taken off Home." in _block(page) and "Pressed by mistake?" in _block(page)
    undo = next(f for f in _forms(page) if f["action"] == ["undo"])
    back = c.post("/lab-marks/pa", data=undo, headers=POST).headers["location"]
    assert [d for d, _t in _texts(bare)] == [A, B] and "Back on Home." in _block(c.get(back).text)
    assert "Pressed by mistake?" not in c.get(to).text  # the same address again offers no Undo that does nothing
    assert [ev["kind"] for _w, ev in events.read(bare.data_root, lab_marks.KINDS, "pa")] == [lab_marks.SEEN, lab_marks.UNSEEN]


def test_a_backlog_goes_with_one_press_and_each_paper_can_come_back(bare):
    _many(bare, 5)
    c = _client(bare)
    form = next(f for f in _forms(c.get("/lab-marks?profile=pa").text) if len(f["paper"]) == 5)
    to = c.post("/lab-marks/pa", data=form, headers=POST).headers["location"]
    page = c.get(to).text
    assert _texts(bare) == [] and 'id="lab-marks"' not in c.get("/?profile=pa").text and "Papers you have seen (5)" in page
    one = next(f for f in _forms(page) if f["action"] == ["back"])
    c.post("/lab-marks/pa", data=one, headers=POST)
    assert [d for d, _t in _texts(bare)] == one["paper"]


def test_a_correction_that_marks_another_result_lists_the_paper_again_and_a_dropped_one_doesnt(bare):
    rec = _write(bare, A, "H", "L", None)
    lab_marks.see(bare.data_root, "pa", "desktop", [_marks(bare).papers[0].shown], auto_read=True)
    assert _texts(bare) == []
    key = rowkey.keys(rec, "lab_results")[0]
    ev = events.new(rowdrop.KIND, doc_id=A, table="lab_results", row=0, row_key=key, status="dropped")
    events.append(bare.data_root, "pa", "desktop", ev)
    assert _texts(bare) == [] and _marks(bare).papers[0].text == SAID_ONE  # the drop counts at once, before any Update database
    _write(bare, A, "H", "L", "H", revision=2)
    assert [d for d, _t in _texts(bare)] == [A]


def test_a_paper_seen_before_the_other_marks_counted_is_listed_once_more(bare):
    rec = _write(bare, A, "H", "A")
    high = rowkey.prints(rec["lab_results"])[0]
    events.append(bare.data_root, "pa", "desktop", events.new(lab_marks.SEEN, papers={A: [high]}))
    assert _texts(bare) == [(A, f"{SAID_ONE} {OTHER_ONE}")]
    lab_marks.see(bare.data_root, "pa", "desktop", [_marks(bare).papers[0].shown], auto_read=True)
    assert _texts(bare) == []


def test_a_press_on_an_old_page_never_hides_a_mark_it_didnt_show(bare):
    _write(bare, A, "H")
    c = _client(bare)
    form = _forms(c.get("/?profile=pa").text)[0]
    _write(bare, A, "H", "H", revision=2)
    r = c.post("/lab-marks/pa", data=form, headers=POST)
    assert r.status_code == 409 and "changed since you opened the page" in r.text and SAID.format(2) in html.unescape(r.text)
    assert events.read(bare.data_root, lab_marks.KINDS, "pa") == []


def test_one_persons_line_never_shows_for_another(bare):
    _write(bare, A, "H")
    _write(bare, B, "L", "L", profile="pb")
    c = _client(bare)
    assert SAID.format(2) not in _block(c.get("/?profile=pa").text) and SAID_ONE not in _block(c.get("/?profile=pb").text)
    c.post("/lab-marks/pb", data={"action": "seen", "paper": _marks(bare).papers[0].shown}, headers=POST)  # pa's paper, said seen as pb
    assert len(_texts(bare)) == 1 and len(_texts(bare, "pb")) == 1


def test_a_paper_that_isnt_theirs_leaves_with_its_line_and_waits_for_the_other_person(rfx):  # noqa: F811
    doc, _c, _to = _checked(rfx, "H")
    root = rfx.data_root
    lab_marks.see(root, "pa", "desktop", [p.shown for p in _marks(rfx).papers if p.doc_id == doc], auto_read=True)
    not_mine.take_out(root, "pa", doc, "desktop", to="pb")
    assert doc not in [p.doc_id for p in (*_marks(rfx).papers, *_marks(rfx, "pb").papers)]
    review_save.verify(root, "pb", doc, _form(review_screen.screen(root, "pb", doc)), "desktop")
    assert doc in dict(_texts(rfx, "pb")) and doc not in [p.doc_id for p in _marks(rfx).papers]
    not_mine.take_out(root, "pb", doc, "desktop", to="pa")
    review_save.verify(root, "pa", doc, _form(review_screen.screen(root, "pa", doc)), "desktop")
    assert doc in [p.doc_id for p in _marks(rfx).settled]  # they had seen these very marks


def test_a_paper_that_cant_be_read_is_said_and_takes_nothing_down(bare):
    _write(bare, A, "H")
    (bare.data_root / "verified" / "pa" / f"{B}.json").write_text("{", encoding="utf-8")
    c = _client(bare)
    said = _block(c.get("/?profile=pa").text)
    assert SAID_ONE in said and "couldn't be read just now" in said
    assert "couldn't be read just now" in html.unescape(c.get("/lab-marks?profile=pa").text)


def test_home_says_nothing_without_a_mark(bare):
    _write(bare, A, None, "N")
    page = _client(bare).get("/?profile=pa").text
    assert 'id="lab-marks"' not in page and "marked" not in page
