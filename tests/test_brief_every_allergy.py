"""Every recorded allergy is on the brief, whole, whatever else it holds; what says there is none isn't one."""

import json
import random
import re
from html import unescape

import pytest
from test_brief import NEEDS_EDGE, _later_tables, _stuff, _verified
from test_brief_allergies import DAY, POST, _act, _import, afx, page  # noqa: F401

from diagnoser import allergy_words, brief, fhir
from diagnoser.allergy_words import condition_names, says_none
from diagnoser.pdflib import pymupdf
from diagnoser.rebuild import run_rebuild
from diagnoser.scrub import Scrubber

SNOMED = "http://snomed.info/sct"
NONE = {"system": SNOMED, "code": "716186003"}


def _doc(n: int) -> str:
    return f"e1{n:014x}"


def _flat(text: str) -> str:
    return "".join(text.split()).casefold()


def _words(text: str | None) -> str:
    return " ".join((text or "").split()).casefold()


def _lines(html: str) -> list[tuple[str, str, str]]:
    """(name, reaction, severity) of each printed line, without the mark of one that isn't confirmed."""
    cells = [re.findall(r'<td class="full">(.*?)</td>', tr, re.S) for tr in re.findall(r"<tr>(<td.*?)</tr>", _box(html), re.S)]
    return [(_words(unescape(c[0]).removesuffix(" (not confirmed)")), _words(unescape(c[1])), _words(unescape(c[2]))) for c in cells]


def _box(html: str) -> str:
    return html[html.index('<section id="allergies">'):].split("<b>Test-confirmed negatives:")[0]


def _rows(fx, **kw) -> list[dict]:
    return brief.current(fx.data_root, fx.ctx.cache_db, "pa", DAY, **kw)["sections"]["allergies"]["rows"]


def _papers(fx, *papers: list[dict]):
    for n, rows in enumerate(papers):
        _verified(fx, _doc(n), allergies=[{"basis": "clinician", "page": 1} | r for r in rows])
    run_rebuild(fx.ctx, fx.cfg)


# ---- every one of them, whole ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(6))
def test_every_recorded_allergy_is_a_line_of_its_own_as_recorded_whatever_else_the_brief_holds(afx, seed):  # noqa: F811
    """The property, on made-up sets: names that repeat, share a code or differ by case, with long texts, on a full brief.
    Each row's name, reaction and severity stand together on one line, and no line holds text of two rows that differ."""
    rnd = random.Random(seed)
    words = ["Amoxicillin", "clavulanate", "synthetic", "peanut", "latex", "no", "none", "known", "allergies", "except", "drug", "denies", "(NKA)", "unknown", "unnamed allergy"]
    reactions = [None, "Hives", "hives ", "ANAPHYLAXIS", "none", "collapsed, " * 25 + "then better", "swelling of the lips"]
    pool = [" ".join(rnd.choices(words, k=rnd.randint(1, 6))) for _ in range(8)]
    said = []
    for n in range(rnd.randint(1, 9)):
        rows = []
        for _ in range(rnd.randint(1, 6)):
            name = rnd.choice(pool)
            row = {"substance": rnd.choice([name, name.upper(), name.replace(" ", "  ")]), "basis": rnd.choice(["test", "clinician", "self"]), "page": 1}
            row |= {k: v for k, v in (("reaction", rnd.choice(reactions)), ("severity", rnd.choice([None, "mild", "severe"])),
                                      ("rxcui", rnd.choice([None, None, "7980", "723"])), ("certainty", rnd.choice([None, "suspected"]))) if v}
            rows.append(row)
        said += rows
        _verified(afx, _doc(n), allergies=rows, med_mentions=[{"name_raw": f"Medicine {n}", "context": "allergy", "page": 1}],
                  conditions=[{"label": f"Allergy to thing {n}", "page": 1}])
        said += [{"substance": f"Medicine {n}"}, {"substance": f"Allergy to thing {n}"}]
    _stuff(afx)
    run_rebuild(afx.ctx, afx.cfg)
    _later_tables(afx, n=8)
    _act(afx, "add", substance="Typed by the person", reaction="itch")
    said.append({"substance": "Typed by the person", "reaction": "itch"})
    said += [{"substance": f"Extended-release combination supplement with an unusually long printed name {i}", "reaction": "rash and swelling of the hands",
              "severity": "moderate"} for i in range(5)]  # `_stuff`'s own
    for _size, limits in brief.FITS:
        got = brief.current(afx.data_root, afx.ctx.cache_db, "pa", DAY, limits=limits)
        assert got["sections"]["allergies"]["more"] == 0
        want = set()
        for r in said:
            name = r["substance"]
            if says_none(name):
                if allergy_words.no_reaction(r.get("reaction")):
                    continue
                name = allergy_words.UNNAMED  # a denial with a reaction beside it
            want.add(tuple(_words(t) for t in (name, r.get("reaction"), r.get("severity"))))
        lines = _lines(brief.render_html(got))
        assert set(lines) == want and len(lines) == len(want)


def test_no_step_that_fits_the_page_caps_the_allergies_or_the_medicines():
    assert not any(caps.keys() & {"allergies", "medications"} for caps in (brief.LIMITS, *(extra for _size, extra in brief.FITS)))


@NEEDS_EDGE
@pytest.mark.slow
@pytest.mark.parametrize("n", [1, 10, 40])
def test_the_pdf_holds_every_allergy_whole_with_edge(afx, n):  # noqa: F811
    long = "Amoxicillin with clavulanate potassium, piperacillin and tazobactam, as printed by the clinic,"
    many = [{"substance": f"{long} NAME{i:02d}END", "reaction": f"Swelling of the lips, the throat and both hands within minutes, REACTION{i:02d}END", "severity": "severe"} for i in range(n)]
    many[-1]["reaction"] = "collapsed after a while, " * 30 + many[-1]["reaction"]
    _stuff(afx)
    _papers(afx, many)
    _later_tables(afx, n=8)
    path, counts = brief.render(afx.cfg, afx.ctx.cache_db, "pa", DAY)
    with pymupdf.open(path) as doc:
        pages = [_flat(doc[i].get_text()) for i in range(counts["brief_pages"])]
    text = "".join(pages)
    for i in range(n):
        assert f"name{i:02d}end" in text and f"reaction{i:02d}end" in text
    assert text.count(_flat("collapsed after a while,")) == 30 and all(pages)
    saved = json.loads((path.parent / brief.INPUT).read_text(encoding="utf-8"))["sections"]
    assert len(saved["labs"]["rows"]) == brief.LIMITS["labs"] or counts["brief_pages"] == 1  # nothing is cut for a page it can't save


# ---- which rows are one ---------------------------------------------------------------------------------------------


def _said(fx) -> list[tuple]:
    return [(r["substance"], r["reaction"], r["severity"]) for r in _rows(fx)]


def test_only_what_says_the_same_is_one_line(afx):  # noqa: F811
    _papers(afx, [{"substance": "Latex", "reaction": "Rash", "severity": "mild", "basis": "self"}], [{"substance": " latex", "reaction": "rash", "severity": "MILD", "basis": "test"}],
            [{"substance": "LATEX", "reaction": "rash", "severity": "mild", "certainty": "suspected"}], [{"substance": "latex", "reaction": "rash"}],
            [{"substance": "Penicillin"}], [{"substance": "latex", "reaction": "anaphylaxis", "severity": "severe"}])
    assert _said(afx) == [("Latex", "Rash", "mild"), ("latex", "rash", None), ("latex", "anaphylaxis", "severe"), ("Penicillin", None, None)]
    first = _rows(afx)[0]
    assert (first["basis"], first["papers"], first["certainty"]) == ("test", 3, None) and first["cite"]
    html = brief.render_html(brief.current(afx.data_root, afx.ctx.cache_db, "pa", DAY))
    assert "test, 3 papers</td>" in html and "(all " not in html


def test_rows_that_share_a_code_or_a_name_stand_together_and_stay_apart(afx):  # noqa: F811
    _papers(afx, [{"substance": "Penicillin G", "rxcui": "7980", "reaction": "hives"}, {"substance": "Aspirin"}, {"substance": "PCN", "rxcui": "7980"}],
            [{"substance": "Bee venom"}, {"substance": "penicillin g", "severity": "severe"}, {"substance": "Aspirin", "certainty": "suspected", "reaction": "itch"}])
    assert _said(afx) == [("Aspirin", None, None), ("Aspirin", "itch", None), ("Bee venom", None, None),
                          ("PCN", None, None), ("Penicillin G", "hives", None), ("penicillin g", None, "severe")]


def test_a_second_substance_and_a_note_keep_their_line_beside_other_papers(page):  # noqa: F811
    """Rows of an import beside other papers' rows of the same allergy: nothing goes missing and no severity spreads."""
    fx, client = page
    pen = {"text": "Penicillin", "coding": [{"system": fhir.RXNORM, "code": "7980"}]}
    hives = {"manifestation": [{"text": "hives"}]}
    _import(fx, {"resourceType": "AllergyIntolerance", "code": pen, "reaction": [hives | {"substance": {"text": "Latex"}}]},
            {"resourceType": "AllergyIntolerance", "code": pen, "reaction": [hives | {"severity": "mild"}]},
            {"resourceType": "AllergyIntolerance", "code": pen, "criticality": "high", "note": [{"text": "went into shock"}], "reaction": [{"manifestation": [{"text": "rash"}], "severity": "mild"}]})
    _papers(fx, [{"substance": "Penicillin", "reaction": "wheeze", "severity": "severe"}])
    assert _said(fx) == [("Penicillin", "hives", "mild"), ("Penicillin", "rash (mild); criticality: high; went into shock", None),
                         ("Penicillin", "wheeze", "severe"), ("Penicillin; Latex", "hives", None)]
    assert "From your papers: Penicillin, Penicillin; Latex." in client.get("/briefs?profile=pa").text  # each name once


# ---- a denial isn't an allergy, and nothing else is taken for one ---------------------------------------------------


@pytest.mark.parametrize("text", [
    "No known allergy (situation)", "No known drug allergy (situation)", "Denies allergies", "Denies", "Not on file", "None on file", "None documented", "None that I know of",
    "N.K.A.", "N. K. A", "NKDA.", "NKFA", "NKDA (No Known Drug Allergies)", "No known allergies (NKA)", "No Known Allergies / Drug Allergies", "No Known Allergies/ADRs", "nothing", "zero",
    "No known allergies to medications", "No known medical allergies", "No known latex allergy", "No known drug, food or environmental allergies", "Patient has no known allergies",
    "Patient denies any known drug allergies", "no-known-allergies", "NO_KNOWN_ALLERGIES", "No information about allergies", "Not allergic to anything", "No allergies at this time",
    "Allergies: none", "No known allergens", "No known\nallergies", "-", "No known drug allergies; no known food allergies"])
def test_a_whole_denial_is_no_allergy(text):
    assert says_none(text)


STAYS = [
    "No known allergies except penicillin", "no known drug allergies but latex", "None besides sulfa", "NKDA, latex", "NKA; penicillin", "No known drug allergies. Foods: peanuts",
    "No known drug allergies to penicillin", "No other known allergies", "No longer allergic to eggs", "No penicillin", "No latex", "No NSAIDs", "No contrast", "No, latex", "Not amoxicillin",
    "Denies penicillin allergy", "Denies allergies except eggs", "None known until 2020", "Nonoxynol-9", "Nickel", "Nil-latex", "Noni", "Nada plant", "Unknown", "Unknown antibiotic",
    "No known allergies?", "No significant allergies", "Allergies: penicillin", "Allergy (NKA)", "penicillin (no known allergies)", "No known allergies / penicillin", "Drug allergies", "NKDA - sulfa",
    "No added sulfites", "Zero-calorie sweetener", "Not sure", "Patient", "Allergies", "No known allergies " + "x" * 300, "Naproxen", "NA-K phosphate", "no-latex"]


@pytest.mark.parametrize("text", STAYS)
def test_anything_beside_or_short_of_a_whole_denial_stays_an_allergy(text):
    assert not says_none(text)


def test_nothing_put_beside_a_denial_is_hidden():
    """Any denial with any name around it, in any of the ways they are joined."""
    names = ("penicillin", "Nuts", "eggs", "Sulfa drugs", "bee venom", "aspirin", "iodine")
    for denial in ("No known allergies", "NKDA", "None", "No", "Denies allergies", "Not on file", "N/A", "No known drug allergies (NKDA)"):
        for joined in ("{} except {}", "{}, {}", "{}; {}", "{} ({})", "{} / {}", "{}. {}", "{} - {}", "{} to {}", "{} {}", "{}: {}", "{}\n{}", "{} and {}"):
            for name in names:
                assert not says_none(joined.format(denial, name)) and not says_none(joined.format(name, denial)), (denial, joined, name)


def test_a_papers_denials_arent_printed_and_whatever_isnt_one_is(afx):  # noqa: F811
    _papers(afx, [{"substance": s} for s in ("Denies allergies", "Not on file", "No known allergy (situation)", "N.K.A.")])
    assert _rows(afx) == [] and brief.allergies_now(afx.data_root, afx.ctx.cache_db, "pa")[1] == []
    _papers(afx, [{"substance": s} for s in STAYS])
    assert {r["substance"] for r in _rows(afx)} == set(STAYS)


def test_a_reaction_beside_a_denial_is_an_allergy_to_check(afx):  # noqa: F811
    _papers(afx, [{"substance": "No known allergies", "reaction": "Hives after penicillin"}, {"substance": "NKDA", "reaction": "none"}])
    (row,) = _rows(afx)
    assert (row["substance"], row["reaction"], row["certainty"]) == ("unnamed allergy", "Hives after penicillin", "suspected")


@pytest.mark.parametrize("typed", ["None that I know of", "Denies allergies", "no known medical allergies", "nothing"])
def test_a_denial_typed_as_an_allergy_is_refused_with_what_to_do(page, typed):  # noqa: F811
    _fx, client = page
    r = client.post("/briefs/pa/allergies", data={"action": "add", "substance": typed}, headers=POST)
    assert r.status_code == 422 and "press No known allergies" in r.text


# ---- an allergy recorded somewhere else ------------------------------------------------------------------------------


def test_a_medicine_and_a_condition_recorded_as_an_allergy_are_listed_as_not_confirmed(page):  # noqa: F811
    fx, client = page
    _verified(fx, _doc(1), med_mentions=[{"name_raw": "Examplecillin", "context": "allergy", "page": 1}, {"name_raw": "Othercillin", "context": "med_list", "page": 1}, {"name_raw": "NKDA", "context": "allergy", "page": 1}],
              conditions=[{"label": label, "page": 1} for label in ("Allergy to penicillin", "Latex allergy without anaphylaxis", "Non-allergic rhinitis", "Asthma", "No known allergies")])
    run_rebuild(fx.ctx, fx.cfg)
    assert [(r["substance"], r["certainty"]) for r in _rows(fx)] == [(s, "suspected") for s in ("Allergy to penicillin", "Examplecillin", "Latex allergy without anaphylaxis")]
    html = client.get("/briefs/pa/preview").text
    assert "Allergy to penicillin (not confirmed)" in html and "Examplecillin (not confirmed)" in html
    assert "Examplecillin (not confirmed)" in client.get("/briefs?profile=pa").text
    _verified(fx, _doc(2), allergies=[{"substance": "examplecillin", "basis": "clinician", "page": 1}])  # stated elsewhere, so confirmed
    run_rebuild(fx.ctx, fx.cfg)
    assert [(r["substance"], r["certainty"]) for r in _rows(fx)][0] == ("examplecillin", None)


def test_which_conditions_are_an_allergy():
    assert condition_names("Penicillin", "Z88.0") and condition_names("Non-allergic rhinitis, allergic to latex")
    assert not condition_names("Nonallergic rhinitis") and not condition_names("Hypertension", "I10") and not condition_names("NKDA")


# ---- an import ------------------------------------------------------------------------------------------------------


def _read(**res):
    return fhir.allergy({"resourceType": "AllergyIntolerance", **res}, Scrubber([]))


@pytest.mark.parametrize("code", [
    {"text": "No known allergies", "coding": [NONE, {"system": "urn:x", "code": "NKA"}]},
    {"text": "No known allergies", "coding": [NONE, {"system": "urn:x", "code": "q1"}]},
    {"text": "No known allergies", "coding": [{"system": "urn:a", "code": "NKA", "display": "No Known Allergies/ADRs"}]},
    {"coding": [{"system": "urn:ips", "code": "no-known-allergies"}]},
    {"coding": [NONE | {"display": "Keine bekannten Allergien"}]},  # the code says it, in whatever language its words are
    {"text": "Keine bekannten Allergien", "coding": [NONE | {"display": "Keine bekannten Allergien"}]},
    {"coding": [NONE | {"system": "urn:oid:2.16.840.1.113883.6.96"}]}])
def test_a_denial_with_a_clinics_own_code_beside_it_names_no_allergy(code):
    row = _read(code=code)
    assert says_none(row["substance"]) and "certainty" not in row


@pytest.mark.parametrize(("more", "name"), [
    ({"coding": [NONE, {"system": fhir.RXNORM, "code": "7980"}]}, "unnamed allergy (RxNorm 7980)"),
    ({"coding": [NONE, {"system": SNOMED, "code": "91936005"}]}, "unnamed allergy (SNOMED CT 91936005)"),
    ({"coding": [NONE, {"system": "http://fdasis.nlm.nih.gov", "code": "Q42T66VG0C"}]}, "unnamed allergy (UNII Q42T66VG0C)"),
    ({"coding": [NONE, {"system": "urn:x", "code": "1", "display": "Penicillin V"}]}, "Penicillin V"),  # words are kept, whoever's they are
    ({"text": "Penicillin", "coding": [NONE]}, "Penicillin"),
    ({"coding": [NONE | {"display": "Penicillin"}]}, "Penicillin"),
    ({"text": "No known allergies except penicillin", "coding": [NONE]}, "No known allergies except penicillin")])
def test_an_allergy_beside_a_denial_is_kept_to_check(more, name):
    row = _read(code=more)
    assert (row["substance"], row["certainty"]) == (name, "suspected")


def test_a_clinics_own_code_with_no_denial_still_tells_of_an_allergy():
    assert _read(code={"coding": [{"system": "urn:x", "code": "q1"}]})["substance"] == "unnamed allergy (code q1)"
    assert _read(code={"text": "Penicillin", "coding": [{"system": "urn:x", "code": "NA"}]}) == {"substance": "Penicillin", "basis": "clinician"}


def test_the_preview_says_it_is_out_of_date_between_an_import_and_the_rebuild(page):  # noqa: F811
    fx, client = page
    url, said = "/briefs/pa/preview", "This preview is out of date."
    run_rebuild(fx.ctx, fx.cfg)
    assert said not in client.get(url).text
    path = _import(fx, {"resourceType": "AllergyIntolerance", "code": {"text": "Penicillin"}})
    assert said in client.get(url).text
    run_rebuild(fx.ctx, fx.cfg)
    html = client.get(url).text
    assert said not in html and "Penicillin" in html
    path.unlink()
    assert said in client.get(url).text

