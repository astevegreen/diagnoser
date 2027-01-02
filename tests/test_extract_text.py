"""`extract` on Markdown and plain text, route B of PLAN §6.4 (step S3a).

Every note here is written by the test into a raw root; the transcriber is a
fake keyed by file hash. The checks run against the note's own lines.
"""

import json
import random
import re
import time
from types import SimpleNamespace

import pytest

from diagnoser import contract, extract, inventory, review_pages, review_save, review_screen, scrub, textdoc
from diagnoser.contract import TEXT_PROMPT_VERSION, TextExtraction, validate_text
from diagnoser.errors import UserError
from diagnoser.fixtures import ADDRESS, EMAIL, MRN, OWNER, PHONE
from diagnoser.inventory import sha256_file
from diagnoser.transcribe import FakeTranscriber, GeminiTranscriber, TranscribeRequest

# Pinned like the PDF contract (tests/test_contract.py): change the text prompt or schema, bump TEXT_PROMPT_VERSION.
PINNED = {"text-7": "65ef1df51bc92819cb131e5301eaaa9b9f6d3ddb9d8b62187adec07f182f8c55"}

NOTE = "\n".join([
    "# Visit summary",  # 1
    f"Patient: {OWNER}, {ADDRESS}, phone {PHONE}, {MRN}",  # 2
    "Quillon came in on 2025-03-14.",  # 3: a single-word name, never masked
    "",  # 4
    "| Test | Result | Range |",  # 5
    "|---|---|---|",  # 6
    "| **Hemoglobin A1c** | 5.4 % | (4.0-5.6) |",  # 7
    "| TSH | 2.1 mIU/L | 0.4-4.0 |",  # 8
    "- LDL cholesterol: 112 mg/dL H",  # 9
    "Urine protein: negative",  # 10
    "Allergy: penicillin, causes hives.",  # 11
    "Ferritin",  # 12
    "38 ng/mL",  # 13
    "Weight 82 kg.",  # 14: a number no row cites
]) + "\n"

ROWS = {
    "doc_type": "visit_note",
    "doc_date": "2025-03-14",
    "lab_results": [
        {"line": 7, "analyte": "Hemoglobin A1c", "value": "5.4", "unit": "%", "ref_range": "4.0-5.6"},
        {"line": 8, "analyte": "TSH", "value": "2.1", "unit": "mIU/L", "ref_range": "0.4-4.0"},
        {"line": 9, "analyte": "LDL cholesterol", "value": "112", "unit": "mg/dL", "flag": "H"},
        {"line": 10, "analyte": "Urine protein", "value": "negative"},
        {"line": 12, "line_end": 13, "analyte": "Ferritin", "value": "38", "unit": "ng/mL"},
    ],
    "allergies": [{"line": 11, "substance": "penicillin", "reaction": "hives"}],
}


@pytest.fixture
def note(fx):
    """A note in raw root pa1, inventoried."""
    path = fx.cfg.raw_roots["pa1"] / "notes" / "visit.md"
    path.parent.mkdir()
    path.write_text(NOTE, encoding="utf-8", newline="\n")
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    return SimpleNamespace(fx=fx, path=path, sha=sha256_file(path), doc_id=sha256_file(path)[:16])


def _run(n, reply=ROWS, model="fake"):
    fake = FakeTranscriber({n.sha: reply}, model=model)
    return extract.run_extract(n.fx.cfg, fake, [n.doc_id]), fake


def _staged(n):
    return json.loads((n.fx.data_root / "staging" / "pa" / f"{n.doc_id}.json").read_text(encoding="utf-8"))


def _kinds(n):
    return sorted((c["table"], c["index"], c["kind"]) for c in _staged(n)["checks"])


def test_the_text_contract_is_pinned_to_its_version():
    assert PINNED.get(TEXT_PROMPT_VERSION) == contract.text_contract_hash(), "bump TEXT_PROMPT_VERSION and re-pin"


def test_text_rows_cite_lines_and_never_a_page():
    ok = validate_text(ROWS)
    assert ok.lab_results[4].line_end == 13
    for bad in ({"page": 1, "analyte": "x", "value": "1"}, {"line": 0, "analyte": "x", "value": "1"}):
        with pytest.raises(UserError, match="text extraction contract"):
            validate_text({"doc_type": "x", "lab_results": [bad]})


def test_a_note_is_staged_with_its_rows_citing_lines(note):
    rep, fake = _run(note)
    assert (rep.staged, rep.skipped) == (1, {}), rep.problems
    s = _staged(note)
    rec = s["record"]
    assert rec["source_kind"] == "text" and rec["lines"] == 14 and "pages" not in rec
    assert rec["extractor_version"] == "text-7+text-1+fake"
    assert s["converter"] == "text-1" and s["encoding"] == "utf-8"
    a1c, tsh, ldl, protein, ferritin = rec["lab_results"]
    assert (a1c["line"], a1c["value_num"], a1c["ref_low"], a1c["ref_high"]) == (7, 5.4, 4.0, 5.6)
    assert "line_end" not in a1c and "page" not in a1c
    assert (ferritin["line"], ferritin["line_end"]) == (12, 13)
    assert protein["value_text"] == "negative"
    assert rec["allergies"] == [{"line": 11, "substance": "penicillin", "reaction": "hives", "basis": "clinician"}]
    assert s["checks"] == [] and s["uncited_lines"] == [14]
    assert rep.uncited_lines == 1 and "1 line(s) of text documents" in "\n".join(extract.summary(rep))
    from diagnoser.records import check_document

    check_document(note.doc_id, rec)


def test_the_listed_identities_are_masked_before_the_text_is_sent(note):
    _, fake = _run(note)
    (call,) = fake.calls
    assert call.pages == () and call.prompt_version == "text-7" and call.converter == "text-1"
    sent = call.text
    for listed in (OWNER, ADDRESS, PHONE, MRN):
        assert listed not in sent
    assert "2: Patient: [redacted], [redacted], phone [redacted], [redacted]" in sent
    assert "3: Quillon came in on 2025-03-14." in sent  # a single-word name stays: it would mask ordinary words
    assert sent.splitlines()[6] == "7: | **Hemoglobin A1c** | 5.4 % | (4.0-5.6) |"


def test_short_identifiers_and_single_word_names_are_not_masked(tmp_path):
    path = tmp_path / "identities.json"
    person = {"names": ["Quillon Testperson", "Quillon"], "identifiers": ["12345", "ZXQ900417"], "phones": ["0142"]}
    path.write_text(json.dumps({"profiles": {"pa": person}}), encoding="utf-8")
    masker = textdoc.Masker.from_identities(path)
    assert masker("A1c 12345, 0142 for Quillon Testperson (ZXQ900417); Quillon") == "A1c 12345, 0142 for [redacted] [redacted]); Quillon"  # the pattern takes an opening bracket, as the scrubber does


ZOE = "Zo\u00eb Fernhollow"


def _masker(tmp_path, **person):
    path = tmp_path / "identities.json"
    path.write_text(json.dumps({"profiles": {"pa": person}}), encoding="utf-8")
    return textdoc.Masker.from_identities(path)


@pytest.mark.parametrize("printed", [
    ZOE, "ZOE FERNHOLLOW", "Fernhollow, Zoe", "Zoe\u0308 Fernhollow", "ZOE\u0308 FERNHOLLOW", "Zo\u00eb Fern\u00adhollow", "Zoe\u200b Fernhollow",
])
def test_a_listed_name_is_masked_whatever_its_accents(tmp_path, printed):
    masker = _masker(tmp_path, names=[ZOE])
    assert masker(f"Seen: {printed}, 5.4 % na\u00efve") == "Seen: [redacted], 5.4 % na\u00efve"
    assert masker("Zoe, Fern, hollow 5.4") == "Zoe, Fern, hollow 5.4"


def test_a_folded_match_of_another_length_masks_the_right_part(tmp_path):
    masker = _masker(tmp_path, names=["Strassen Quillfeather", "\u00c6sa Wei\u00dfdorn"])
    assert masker("\u00e9 Stra\u00dfen Quillfeather 1.2") == "\u00e9 [redacted] 1.2"
    assert masker("\u00df AESA WEISSDORN \u00df 3.4") == "\u00df [redacted] \u00df 3.4"


def test_what_the_list_masks_as_written_stays_masked(tmp_path):
    masker = _masker(tmp_path, names=["Zoe\u0308 Fernhollow"], identifiers=["ZXQ900417"], phones=["555-010-0142"])
    assert masker(f"{ZOE} ZXQ-900417 (555) 010 0142") == "[redacted] [redacted] [redacted]"
    assert textdoc.Masker([])("Zoe Fernhollow") == "Zoe Fernhollow"


@pytest.mark.parametrize(("name", "lines", "masked"), [
    (ZOE, ["Seen: Zoe Fern-", "  hollow, 5.4", "TSH 2.1"], ["Seen: [redacted]", "  [redacted], 5.4", "TSH 2.1"]),
    ("Zoe Fern-Hollow", ["Zo\u00eb Fern- ", "Hollow 5.4"], ["[redacted] ", "[redacted] 5.4"]),
    (ZOE, ["Zoe Fernhollow well-", "being"], ["[redacted] well-", "being"]),
])
def test_a_name_broken_at_a_line_end_is_masked_and_the_lines_stay(tmp_path, name, lines, masked):
    assert _masker(tmp_path, names=[name]).lines(lines) == masked


def test_values_on_two_lines_never_read_as_one_listed_number(tmp_path):
    lines = ["Glucose 555-", "0100142 88"]
    assert _masker(tmp_path, phones=["555-0100142"]).lines(lines) == lines


JANE = {"names": ["Jane Q Sample", "Jane Sample"], "addresses": ["12 Oak Lane, Springfield, IL 62704"], "identifiers": ["A 12345"]}


@pytest.mark.parametrize(("lines", "masked"), [
    (["Seen: Jane", "Sample today"], ["Seen: [redacted]", "[redacted] today"]),
    (["JANE", "", "Q", "SAMPLE"], ["[redacted]", "", "[redacted]", "[redacted]"]),
    (["| Name | Jane | Sample | 5.4 |"], ["| Name | [redacted] | [redacted] | 5.4 |"]),
    (["| Sample |", "|---|", "| Jane | 41 |"], ["| [redacted] |", "|---|", "| [redacted] | 41 |"]),
    (["| 12 Oak Lane |", "|:-:|", "| Springfield, IL 62704 |"], ["| [redacted] |", "|:-:|", "| [redacted] |"]),
    (["Jane | Test", "-|-", "Sample | 5"], ["Jane | Test", "-|-", "Sample | 5"]),
    (["| Jane |", "| - |", "| Sample |"], ["| [redacted] |", "| - |", "| [redacted] |"]),
    (["\u2022 Jane", "\u2022 Sample", "==Jane==&#160;[Sample][1]"], ["\u2022 [redacted]", "\u2022 [redacted]", "==[redacted]==&#160;[[redacted]][1]"]),
    (["> - Jane", "> - Sample"], ["> - [redacted]", "> - [redacted]"]),
    (["1. Jane", "2. Sample"], ["1. [redacted]", "2. [redacted]"]),
    (["Jane **Sample** 5.4"], ["[redacted] **[redacted]** 5.4"]),
    (["**Jane** _Q._ Sample"], ["**Jane** _Q._ Sample"]),  # "Q." isn't the listed "Q"
    (["J**ane** ~~Sam~~ple"], ["[redacted]**[redacted]** ~~[redacted]~~[redacted]"]),
    (["[Jane](x.html) <b>Sample</b><br>TSH 2.1"], ["[[redacted]](x.html) <b>[redacted]</b><br>TSH 2.1"]),
    (["J\u00e1ne", "Sam-", "ple, 5.4"], ["[redacted]", "[redacted]", "[redacted], 5.4"]),
    (["12 Oak Lane", "Springfield, IL", "62704", "88"], ["[redacted]", "[redacted]", "[redacted]", "88"]),
    (["12 **Oak** Lane | Springfield | IL 62704 | 5.4"], ["[redacted] **[redacted]** [redacted] | [redacted] | [redacted] | 5.4"]),
])
@pytest.mark.parametrize("personal", [False, True])
def test_a_name_or_address_split_by_lines_cells_or_marks_is_masked_and_the_rest_stays(tmp_path, lines, masked, personal):
    _masker(tmp_path, **JANE)
    # A personal document's masker also masks each word of a listed name, so "Jane" alone goes there.
    if personal and masked == lines:
        masked = [line.replace("Jane", "[redacted]").replace("Sample", "[redacted]") for line in lines]
    assert textdoc.Masker.from_identities(tmp_path / "identities.json", personal).lines(lines) == masked


@pytest.mark.parametrize("lines", [
    ["| Vitamin A | 12345 | pg/mL |", "| TSH | 12 | mIU/L |", "| Oak pollen | 0.12 | kU/L |"],
    ["Vitamin A", "12345", "2025-03-14", "Lisinopril 10 mg"],  # a listed ID's parts are never put together
    ["Oak Lane Clinic", "Springfield, IL", "62704 cells/uL"],
    ["TSH 5.12", "Oak Lane, Springfield, IL 62704"],  # a decimal is never cut
    ["12 Oak Lane, Springfield, IL", "62704.5"],
    ["Jane | 5.4 | Sample"],  # something stands between
    ["Jane: sample hemolyzed", "First: Jane", "Last: Sample"],
    ["Jane", "Samples: 2"],
    ["JaneSample"],
])
def test_values_dates_doses_and_test_names_beside_a_split_stay(tmp_path, lines):
    assert _masker(tmp_path, **JANE).lines(lines) == lines


def test_a_split_name_never_uses_up_a_word_of_another(tmp_path):
    masker = _masker(tmp_path, names=["Jane Sample", "Sample Quill"])
    assert masker.lines(["Jane Sample", "Quill 5.4"]) == ["[redacted]", "[redacted] 5.4"]


def test_a_name_with_its_own_hyphen_broken_there_is_masked_over_three_lines(tmp_path):
    assert _masker(tmp_path, names=["Zoe Fern-Hollow"]).lines(["Zoe", "Fern-", "Hollow 5.4"]) == ["[redacted]", "[redacted]", "[redacted] 5.4"]


def test_a_personal_document_masks_an_address_over_lines_even_after_a_decimal_comma(tmp_path):
    _masker(tmp_path, **JANE)
    masker = textdoc.Masker.from_identities(tmp_path / "identities.json", personal=True)
    assert masker.lines(["5,12 Oak", "Lane, Springfield, IL 62704"]) == ["5,[redacted]", "[redacted]"]


def test_a_long_document_of_marks_is_masked_quickly(tmp_path):
    masker = _masker(tmp_path, **JANE)
    for piece in ("Jane ", "Jane<a ", "J*", "- - ", "|---", "|:- ", "\n|", "12 Oak Lane\n", "Jane\n\n - "):
        lines = (piece * (textdoc.MAX_BYTES // len(piece))).split("\n")
        start = time.perf_counter()
        assert len(masker.lines(lines)) == len(lines)
        assert time.perf_counter() - start < 20


def test_a_broken_name_is_masked_in_what_is_sent(fx):
    path = fx.cfg.raw_roots["pa1"] / "broken.md"
    first, last = OWNER.split()[0], OWNER.split()[-1]
    path.write_text(f"Seen: {first} {last[:4]}-\n{last[4:]} today\nTSH 2.1\n", encoding="utf-8")
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    sha = sha256_file(path)
    fake = FakeTranscriber({sha: {"doc_type": "visit_note", "lab_results": [{"line": 3, "analyte": "TSH", "value": "2.1"}]}})
    extract.run_extract(fx.cfg, fake, [sha[:16]])
    assert fake.calls[0].text == "1: Seen: [redacted]\n2: [redacted] today\n3: TSH 2.1"


def test_the_cache_holds_until_the_converter_changes(note, monkeypatch):
    _run(note)
    rep, fake = _run(note)
    assert rep.cached == 1 and fake.calls == []
    monkeypatch.setattr(textdoc, "CONVERTER_VERSION", "text-2")
    rep, fake = _run(note)
    assert rep.cached == 0 and len(fake.calls) == 1
    assert _staged(note)["transcripts"]["main"]["converter"] == "text-2"


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda r: r["lab_results"][1].update(value="4.0"), ("lab_results", 1, "value_is_ref_bound")),
        (lambda r: r["lab_results"][1].update(value="5.4"), ("lab_results", 1, "value_from_other_line")),
        (lambda r: r["lab_results"][1].update(value="7.7"), ("lab_results", 1, "value_not_next_to_name")),
        (lambda r: r["lab_results"][1].update(analyte="Free T4"), ("lab_results", 1, "test_name_not_on_lines")),
        (lambda r: r["lab_results"][3].update(value="positive"), ("lab_results", 3, "value_not_next_to_name")),
        (lambda r: r["lab_results"][4].update(line_end=None), ("lab_results", 4, "value_from_other_line")),
        (lambda r: r["lab_results"][1].update(line=40), ("lab_results", 1, "line_not_in_document")),
        (lambda r: r["allergies"][0].update(reaction="anaphylaxis and swelling"), ("allergies", 0, "text_not_on_lines")),
    ],
)
def test_the_checks_catch_misreads(note, change, expected):
    reply = json.loads(json.dumps(ROWS))
    change(reply)
    rep, _ = _run(note, reply)
    assert rep.staged == 1, rep.problems
    assert expected in _kinds(note)
    assert all("line" in c for c in _staged(note)["checks"])


def test_a_bound_from_the_rows_own_range_is_flagged_when_the_lines_print_none(note):
    reply = json.loads(json.dumps(ROWS))
    reply["lab_results"][2].update(value="112", ref_range="<112")  # line 9 prints no range
    _run(note, reply)
    assert ("lab_results", 2, "value_is_ref_bound") in _kinds(note)


def test_flags_are_checked_against_the_ranges(note):
    reply = json.loads(json.dumps(ROWS))
    reply["lab_results"][0]["flag"] = "H"  # 5.4 in 4.0-5.6
    _run(note, reply)
    assert ("lab_results", 0, "flag_disagrees") in _kinds(note)


def test_a_date_is_never_taken_as_a_result():
    rows = {"lab_results": [{"line": 1, "analyte": "A1c", "value": "5.4"}]}
    found, uncited = textdoc.check_text(rows, ["A1c 03/14/2025 5.4", "Seen 2025-03-14"])
    assert found == [] and uncited == []


def test_an_identity_in_a_lab_row_is_blanked_and_flagged(note):
    reply = json.loads(json.dumps(ROWS))
    reply["lab_results"][1]["specimen"] = "serum"
    reply["lab_results"][1]["analyte"] = f"TSH {MRN}"
    rep, _ = _run(note, reply)
    assert rep.staged == 1, rep.problems
    row = _staged(note)["record"]["lab_results"][1]
    assert "analyte_raw" not in row and row["line"] == 8
    assert ("lab_results", 1, "identity_in_row") in _kinds(note)


def test_a_long_text_not_split_by_a_scan_yet_is_skipped(note, monkeypatch):
    monkeypatch.setattr(textdoc, "MAX_LINES", 10)
    rep, fake = _run(note)
    assert rep.staged == 0 and fake.calls == []
    assert list(rep.skipped) == ["over 10 lines or 300 KB; scan the record folders again to split it into parts"]


def test_a_windows_1252_note_is_read_and_counted(fx):
    path = fx.cfg.raw_roots["pa1"] / "old note.txt"
    path.write_bytes("Café visit\nTSH 2.1\n".encode("cp1252"))
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    sha = sha256_file(path)
    reply = {"doc_type": "visit_note", "lab_results": [{"line": 2, "analyte": "TSH", "value": "2.1"}]}
    rep = extract.run_extract(fx.cfg, FakeTranscriber({sha: reply}), [sha[:16]])
    assert rep.staged == 1, rep.problems
    assert rep.checks == {"decoded_as_windows_1252": 1}
    s = json.loads((fx.data_root / "staging" / "pa" / f"{sha[:16]}.json").read_text(encoding="utf-8"))
    assert s["encoding"] == "cp1252"


def test_a_table_still_waits_for_its_importer(fx):
    path = fx.cfg.raw_roots["pa1"] / "export.csv"
    path.write_text("test,result\nTSH,2.1\n", encoding="utf-8")
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    rep = extract.run_extract(fx.cfg, FakeTranscriber({}), [sha256_file(path)[:16]])
    assert rep.skipped == {"no matching source mapping": 1}


def test_a_staged_text_document_waits_for_its_review_screen(note):
    _run(note)
    screen = review_screen.screen(note.fx.data_root, "pa", note.doc_id)
    assert screen["page_images"] is False
    with pytest.raises(UserError, match="who wrote"):
        review_save.verify(note.fx.data_root, "pa", note.doc_id, {"authored_by": ""}, "desktop")
    assert not (note.fx.data_root / "verified" / "pa" / f"{note.doc_id}.json").exists()


def test_gemini_gets_the_numbered_lines_alone_under_the_text_schema():
    class Models:
        calls = []

        def generate_content(self, **kwargs):
            self.calls.append(kwargs)
            return SimpleNamespace(text=json.dumps(ROWS))

    models = Models()
    req = TranscribeRequest("ab" * 32, (), prompt_version="text-7", text="1: TSH 2.1", converter="text-1")
    out = GeminiTranscriber(model="gemini-test", client=SimpleNamespace(models=models)).transcribe(req)
    assert out == ROWS
    (call,) = models.calls
    assert call["config"].response_schema is TextExtraction and call["config"].tools is None
    assert call["config"].system_instruction == contract.TEXT_PROMPT
    wrote, part = call["contents"]
    assert wrote.text == contract.AUTHOR_LINES["provider"]
    assert part.inline_data is None and part.text.endswith("1: TSH 2.1")
    with pytest.raises(UserError, match="prompt"):
        GeminiTranscriber(client=SimpleNamespace(models=models)).transcribe(
            TranscribeRequest("ab" * 32, (), prompt_version="extract-2", text="1: x")
        )


def test_a_listed_email_is_masked(fx):
    masker = textdoc.Masker.from_identities(fx.files["identities"])
    assert masker(f"Reply to {EMAIL} please") == "Reply to [redacted] please"


def test_a_text_over_the_byte_limit_is_skipped(note, monkeypatch):
    monkeypatch.setattr(textdoc, "MAX_BYTES", 100)
    rep, fake = _run(note)
    assert rep.staged == 0 and fake.calls == []
    assert list(rep.skipped) == ["over 3,000 lines or 0 KB; scan the record folders again to split it into parts"]


def test_two_values_swapped_on_one_line_are_caught():
    rows = {"lab_results": [{"line": 1, "analyte": "AST", "value": "44"}, {"line": 1, "analyte": "ALT", "value": "31"}]}
    found, _ = textdoc.check_text(rows, ["AST 31 U/L, ALT 44 U/L"])
    assert sorted((c.index, c.kind) for c in found) == [(0, "value_not_next_to_name"), (1, "value_not_next_to_name")]


def test_a_date_read_as_a_value_is_flagged():
    rows = {"lab_results": [{"line": 1, "analyte": "A1c", "value": "2025-03-14"}]}
    found, _ = textdoc.check_text(rows, ["A1c 2025-03-14 5.4"])
    assert [c.kind for c in found] == ["value_not_next_to_name"]


def test_ranges_and_titers_are_not_dates():
    rows = {"lab_results": [{"line": 1, "analyte": "Cholesterol", "value": "200", "ref_range": "0.0-200"},
                            {"line": 2, "analyte": "ANA titer", "value": "1:40"}]}
    found, uncited = textdoc.check_text(rows, ["Cholesterol 200 (0.0-200)", "ANA titer 1:40", "Repeat titer 1:80"])
    assert found == [] and uncited == [3]


def test_crlf_and_decomposed_text_keep_the_inventorys_line_numbers(fx):
    path = fx.cfg.raw_roots["pa1"] / "windows note.txt"
    cr, lf = chr(13), chr(10)
    path.write_bytes(f"Cafe{chr(0x301)} visit{cr}{lf}{cr}{lf}TSH 2.1{cr}Weight 82{cr}{lf}".encode("utf-8"))
    entries = inventory.scan(fx.cfg).inventory
    inventory.write(fx.cfg, entries)
    sha = sha256_file(path)
    assert entries.entries[sha[:16]].lines == 4
    lines, _ = textdoc.read_lines(path)
    assert lines == ["Café visit", "", "TSH 2.1", "Weight 82"]
    reply = {"doc_type": "visit_note", "lab_results": [{"line": 3, "analyte": "TSH", "value": "2.1"}]}
    rep = extract.run_extract(fx.cfg, FakeTranscriber({sha: reply}), [sha[:16]])
    assert rep.staged == 1 and rep.uncited_lines == 1, rep.problems
    assert "By route: 0 PDF or image, 1 text, Word or web page." in "\n".join(extract.summary(rep))


def test_a_text_documents_page_image_is_refused(note):
    with pytest.raises(UserError, match="lines, not pages"):
        review_pages.page_png(note.fx.cfg, note.doc_id, 1)


@pytest.mark.parametrize("line", ["CRP < 0.5 mg/L (0.0-1.0)", "CRP <0.5 mg/L (0.0-1.0)"])
def test_a_dropped_comparator_is_caught_and_a_kept_one_passes(line):
    def kinds(value):
        found, _ = textdoc.check_text({"lab_results": [{"line": 1, "analyte": "CRP", "value": value}]}, [line])
        return [c.kind for c in found]

    assert kinds("<0.5") == [] and kinds("< 0.5") == []
    assert kinds("0.5") == ["value_not_next_to_name"]


@pytest.mark.parametrize(
    ("analyte", "printed", "read"),
    [("Zindle PCR", "Not Detected", "Detected"), ("Zindle Ab", "Non Reactive", "Reactive"), ("Zindle Ab", "None Seen", "Seen")],
)
def test_a_qualitative_result_read_without_its_negator_is_caught_in_text(analyte, printed, read):
    def kinds(value):
        found, _ = textdoc.check_text({"lab_results": [{"line": 1, "analyte": analyte, "value": value}]}, [f"{analyte}: {printed}"])
        return [c.kind for c in found]

    assert kinds(printed) == []
    assert kinds(read) == ["value_not_next_to_name"]


def test_a_text_result_is_not_taken_from_the_next_tests_name_on_in_text():
    rows = {"lab_results": [{"line": 1, "analyte": "Leukocytes", "value": "Detected"}, {"line": 1, "analyte": "Nitrite", "value": "Detected"}]}
    found, _ = textdoc.check_text(rows, ["Leukocytes Not Detected Nitrite Detected"])
    assert [(c.index, c.kind) for c in found] == [(0, "value_not_next_to_name")]


def test_a_unit_unlike_the_ranges_says_why_no_flag_is_compared_in_text():
    # The bounds are in another scale, so no flag is compared; the highlight says so (ING-16).
    rows = {"lab_results": [{"line": 1, "analyte": "Zindle", "value": "12.0", "unit": "mg/dL", "ref_range": "0.0-3.0 mg/L"}]}
    found, _ = textdoc.check_text(rows, ["Zindle 12.0 mg/dL (0.0-3.0 mg/L)"])
    assert [(c.kind, c.line) for c in found] == [("unit_differs_from_range", 1)]


def test_a_range_in_a_synonym_of_the_unit_is_compared_in_text():
    # K/uL and x10^3/uL convert alike in the unit table: the range is in the value's scale, so the flag check runs.
    rows = {"lab_results": [{"line": 1, "analyte": "Zindle", "value": "12.0", "unit": "K/uL", "ref_range": "4.0-11.0 x10^3/uL"}]}
    found, _ = textdoc.check_text(rows, ["Zindle 12.0 K/uL (4.0-11.0 x10^3/uL)"])
    assert [(c.kind, c.line) for c in found] == [("out_of_range", 1)]


# ---- the quicker search finds the same ------------------------------------------------

LISTED = ["Testperson Quillon-Fernhollow", "Mu\u00f1oz, Jos\u00e9", "Ana", "S\u00f8ren \u00c5se", "\u0130pek T\u0131st", "\u017fam Kelvin", "[Brack] Et",
          "^Hat Name", "-Dash Name", "TST-00012345", "12-345", "1-555-010-1234", "15550101234", "5550101234", "+15550109999", "(555) 010-9999",
          "#4455667", "A1", "12 Fake Street, Faketown, ZZ 00000", "1-3 Test Way", "quillon@example.org"]
BETWEEN = [" ", " ", ", ", "\n", "-\n", "|", "**", "_", "^", "", "\u00ad", "2", "7.", ".5 ", "[struck out: ", "\n> ", "\n- ", "<b>", "\t", "(", "+1 ", "x", "\u0301", "\u212a"]


def _tried(rng, listed):
    """Listed texts as people and exports write them: another case, another order, broken up, or something beside them."""
    out = []
    for _ in range(40):
        t = rng.choice(listed)
        t = rng.choice([t, t, t.upper(), t.lower(), scrub.fold(t)])
        words = t.split()
        if rng.random() < 0.3:
            words = words[-1:] + words[:-1]
        t = "".join(w + (rng.choice(BETWEEN) if rng.random() < 0.6 else " ") for w in words)
        at = rng.randint(0, len(t))
        out.append((t[:at] + rng.choice(BETWEEN) + t[at:] if rng.random() < 0.3 else t) + rng.choice(BETWEEN))
    return "".join(out)


def test_looking_at_the_first_character_first_changes_no_match():
    rng = random.Random(7)
    hits = 0
    for _ in range(150):
        listed = set(rng.sample(LISTED, 6))
        text = _tried(rng, sorted(listed))
        plain = re.compile("|".join(map(scrub.term_pattern, sorted(listed, key=lambda t: (-len(t), t)))), re.IGNORECASE)
        found = [m.span() for m in scrub.one_of_terms(listed).finditer(text)]
        assert found == [m.span() for m in plain.finditer(text)]
        masker = textdoc.Masker(sorted(listed), personal=True)
        split = [m.span() for rx in masker._split for m in rx.finditer(text)]
        assert masker._split_matches(text) == split
        for line in text.split("\n"):
            assert masker._listed(line) == scrub.mask_spans(line, [way for _, way in masker._ways])
        hits += len(found) + len(split)
    assert hits > 1000


@pytest.mark.parametrize("term", LISTED)
def test_a_match_starts_with_a_character_it_is_looked_for_by(term):
    start = re.compile(scrub.may_start(scrub.begins(term)), re.IGNORECASE)
    rng = random.Random(3)
    found = [(m, text) for text in (_tried(rng, [term]) for _ in range(20)) for m in re.finditer(scrub.term_pattern(term), text, re.IGNORECASE)]
    assert found and all(start.match(text, m.start()) for m, text in found)


def test_every_personal_shape_needs_a_digit_or_an_at_sign():
    # `_IN_EVERY_SHAPE` lets a line without either skip them; look at it again when a shape is added.
    assert textdoc.PERSONAL_SHAPES == ("email", "phone", "ssn", "street", "labelled_id")
    line = "Account No. ABCD-EFGH, Policy: ABCDEF, Fake Street, quillon at example.org"
    assert not any(scrub.DETECTORS[k].search(line) for k in textdoc.PERSONAL_SHAPES)


def test_two_maskers_have_one_version_only_when_they_mask_alike():
    made = [textdoc.Masker(["Testperson Quillon", *more], personal, single) for more, personal, single in (
        ([], False, None), ([], True, None), ([], True, ["Quillon"]), (["Ana"], True, ["Quillon"]), (["12 Fake Street"], True, ["Quillon"]))]
    assert len({m.version for m in made}) == len(made)
    assert textdoc.Masker(["Testperson Quillon"], True).version == made[1].version
