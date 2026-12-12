"""Listed names in the spellings records use: without accents, with invisible characters, glued to digits or `_`, broken
at a line's end (PLAN §4.2). Both scrubbers, and end to end through `doc`, `query` and `context`. Every name is made up."""

import json

import pytest
from conftest import confirm_settings
from dx_scenario import ISSUE, put, scenario, stamp

from diagnoser import extract, genome_reports, inventory, issues
from diagnoser.agent_scrub import for_agents
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import run_rebuild
from diagnoser.scrub import MASK, Scrubber

NAMES = ["Quillon Testperson", "Zoë Fernhollow", "Jose Muñoz", "Renee Oakhurst", "Ana Brightwell", "Wendel Großfeld", "Cæcilie Sœrholm"]
SHY, ZWSP = "­", "​"

# Each text with what is left of it once the name is masked.
VARIANTS = {
    "ZOE FERNHOLLOW": MASK,
    "Zoe reports": f"{MASK} reports",
    "MUNOZ, JOSE": MASK,
    "Muñoz, José": MASK,
    "Renée Oakhurst": MASK,
    f"Fern{SHY}hollow": MASK,
    f"Fern{ZWSP}hollow": MASK,
    "Test-\nperson reports": f"{MASK} reports",
    "Fern-\r\n  hollow": MASK,
    "Testperson_scan.pdf": f"{MASK}_scan.pdf",
    "Testperson2024": f"{MASK}2024",
    "2024Testperson": f"2024{MASK}",
    "QUILLON_TESTPERSON": MASK,
    "FERNHOLLOW_ZOE_scan.pdf": f"{MASK}_scan.pdf",
    "TESTPERSON_QUILLON_scan.pdf": f"{MASK}_scan.pdf",
    f"café Fern{SHY}hollow, then": f"café {MASK}, then",  # the text around a match keeps its own spelling
    # A fold that changes the length (ß to ss, æ to ae, œ to oe), before, in and after the match: the rest stays as written.
    "seen by GROSSFELD today": f"seen by {MASK} today",
    "Großstraße: Grossfeld, Wendel; Maße 2": f"Großstraße: {MASK}; Maße 2",
    "Præsens CAECILIE SOERHOLM, Œuvre": f"Præsens {MASK}, Œuvre",
    "Soerholm-ward, æon": f"{MASK}-ward, æon",
    "Cæcilie Sœrholm2024": f"{MASK}2024",
    # A name written with its combining mark apart (NFD) in the text.
    "Patient Zoë Fernhollow (née)": f"Patient {MASK} (née)",
    "ZOË reports, Fernhollow2024": f"{MASK} reports, {MASK}2024",
}
# A listed "Ana" is a short part: glued to digits or `_` it is a test name. Units are never folded (no NFKC).
STAY = ["ANA2 screen", "ANA_IFA titer", "Banana", "Anakinra", "WBC 6.1 x10⁹/L", "10³/µL", "½ tab", "naïve T cells", "well-\nknown"]


def _root(tmp_path):
    (tmp_path / "private").mkdir()
    person = {"names": NAMES, "identifiers": [], "phones": [], "addresses": [], "emails": []}
    (tmp_path / "private" / "identities.json").write_text(json.dumps({"profiles": {"pa": person}}), encoding="utf-8")
    (tmp_path / "private" / "profiles.toml").write_text('[profiles.pa]\ndisplay_name = "Quillon Testperson"\n', encoding="utf-8")
    return tmp_path


@pytest.fixture(params=["extraction", "agents"])
def scrub(request, tmp_path):
    root = _root(tmp_path)
    return Scrubber.from_identities(root / "private" / "identities.json") if request.param == "extraction" else for_agents(root)


@pytest.mark.parametrize("text", VARIANTS)
def test_a_name_in_another_spelling_is_masked(scrub, text):
    assert scrub(text) == VARIANTS[text]
    assert scrub.survivors(text) == ["known"]


@pytest.mark.parametrize("text", STAY)
def test_test_names_units_and_other_words_stay(scrub, text):
    assert scrub(text) == text and not scrub.survivors(text)


def test_a_genome_value_with_a_name_in_it_is_masked(tmp_path):
    scrub = for_agents(_root(tmp_path))
    assert genome_reports.agent_text(scrub, "FERNHOLLOW_ZOE_R1.vcf") == f"{MASK}_R1.vcf"
    assert genome_reports.agent_text(scrub, "Fernhollow2024_R1") == f"{MASK}2024_R1"


# ---- end to end -------------------------------------------------------------------------------------------------------

NOTE = ["Visit note", "Patient: ZOE FERNHOLLOW", "Zoe reports the rash spread", "Seen with MUNOZ, JOSE today",
        "Attachment FERNHOLLOW_ZOE_scan.pdf", "Portal ref Fernhollow2024", f"Signed Fern{SHY}hollow", "patient Fern-", "hollow reports"]
LEAKS = ["ZOE", "Zoe", "MUNOZ", "JOSE", "FERNHOLLOW", "Fernhollow", "Fern", "hollow"]


def _list_names(fx):
    path = fx.data_root / "private" / "identities.json"
    ids = json.loads(path.read_text(encoding="utf-8"))
    ids["profiles"]["pa"]["names"] += ["Zoë Fernhollow", "Jose Muñoz"]
    path.write_text(json.dumps(ids, ensure_ascii=False), encoding="utf-8")


def _leaks(text):
    return [w for w in LEAKS if w in text]


def test_a_note_with_the_names_in_other_spellings_reaches_no_agent(fx, run):
    _list_names(fx)
    note = fx.cfg.raw_roots["pa1"] / "visit-note.md"
    note.write_text("\n".join(NOTE) + "\n", encoding="utf-8")
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    doc_id = sha256_file(note)[:16]
    assert extract.run_extract(fx.cfg, None, [doc_id], text_as_note=True).staged == 1
    staged = fx.data_root / "staging" / "pa" / f"{doc_id}.json"
    record = json.loads(staged.read_text(encoding="utf-8"))["record"]
    assert not _leaks(record["notes"][0]["text"]) and "rash spread" in record["notes"][0]["text"]
    # As the review screen would verify it, unchanged; a check-in typed on the page is never reviewed.
    record |= {"revision": 1, "machine": "desktop", "verified_at": "2025-03-20T10:00:00Z", "quality": "good", "doc_date": "2025-04-01"}
    (fx.data_root / "verified" / "pa" / f"{doc_id}.json").write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    scenario(fx)
    put(fx, issues.CHECKIN, stamp(1, 8), issue_id=ISSUE, severity=4, notes="Zoe says MUNOZ, JOSE drove her; see FERNHOLLOW_ZOE_scan.pdf")
    run_rebuild(fx.ctx, fx.cfg)
    confirm_settings(fx)
    for argv in (["doc", doc_id], ["query", f"SELECT text FROM notes WHERE doc_id = '{doc_id}'"], ["context", ISSUE]):
        code, out, err = run(fx.ctx, *argv)
        assert code == 0 and MASK in out and not _leaks(out + err), argv
    assert "drove her" in out
