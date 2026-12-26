"""Two people's papers in one folder that only one of them listed: each new paper waits for "whose is it?", with the
printed name beside the question; and a paper goes to the other person at any time, read or not."""

import json

import pymupdf
import pytest

from diagnoser import extract, fixtures, inventory, not_mine, review, setup_page, whose_peek
from test_add_new_papers import POST, _client, _scan

DAD, HER = "Aldous Fennimore", "Petra Fennimore"
LAB = "Glucose 95 mg/dL 70-99\nSodium 140 mmol/L 135-145\n"


def _profiles(root, dads="[]", hers='["hh1"]', more=""):
    (root / "private" / "profiles.toml").write_text(
        f'[profiles.pa]\ndisplay_name = "{DAD}"\nbirth_date = 1948-03-02\nraw_roots = {dads}\n\n'
        f'[profiles.pb]\ndisplay_name = "{HER}"\nbirth_date = 1979-06-05\nraw_roots = {hers}\n{more}', encoding="utf-8")
    (root / "private" / "identities.json").write_text(json.dumps({"version": 1, "profiles": {
        "pa": {"names": [DAD]}, "pb": {"names": [HER]}}}), encoding="utf-8")


@pytest.fixture
def shared(fx):
    """Her folder holds three of her father's papers and one of hers; he was added without a folder."""
    for folder in fx.cfg.raw_roots.values():
        for p in [p for p in folder.rglob("*") if p.is_file()]:
            p.unlink()
    whose_peek._seen.clear()
    base = fx.cfg.raw_roots["hh1"]
    _profiles(fx.data_root)
    (base / "one.md").write_text(f"Patient: {DAD}\nDate: 2025-03-04\n{LAB}", encoding="utf-8")
    (base / "two.md").write_text(f"Patient: {DAD}\nDate: 2025-04-04\n{LAB}", encoding="utf-8")
    (base / "hers.md").write_text(f"Patient: {HER}\nDate: 2025-05-04\n{LAB}", encoding="utf-8")
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), f"Patient: {DAD}\nDate of birth: 1948-03-02\nReport of 2025-06-04\n" + LAB + "words of a report here\n" * 10)
        doc.save(base / "three.pdf")
    _scan(fx.cfg)
    fx.ids = {e.name.partition(".")[0]: d for d, e in _inv(fx).entries.items() if not e.missing}
    fx.state, fx.page = _client(fx)
    return fx


def _inv(fx):
    return inventory.Inventory.load(fx.data_root / "private" / "inventory.json")


def _whose(fx):
    inv, owners = _inv(fx), inventory.root_owners(fx.data_root)
    return {name: inventory.profile_of(inv.entries[d], owners) for name, d in fx.ids.items()}


def _note(fx, *names):
    """Read the papers into local notes, as one that is kept on this computer is."""
    rep = extract.run_extract(fx.cfg, None, [fx.ids[n] for n in names], text_as_note=True)
    return rep


def test_every_paper_waits_when_another_person_has_no_folder(shared):
    assert _whose(shared) == dict.fromkeys(("one", "two", "three", "hers"))
    assert _note(shared, "one", "two", "three", "hers").staged == 0  # nothing is read or sent before the answer
    _, preview = setup_page.select_extract_candidates(shared.cfg, text_as_note=True)
    assert preview.files == [] and preview.skipped[setup_page.NO_PERSON] == 4
    page = shared.page.get("/setup/run/extract").text
    assert 'name="confirm"' not in page and "Read these papers" not in page and "say whose they are" in page

    page = shared.page.get("/inventory").text
    section = page[page.index('id="assign"'):].split("</section>")[0]
    assert "4 still undecided" in section and "None of them is read or sent until you say" in section
    assert section.count(f"Name printed on it: <strong>{DAD}</strong> (like {DAD})") == 3
    assert section.count(f"Name printed on it: <strong>{HER}</strong> (like {HER})") == 1
    assert "selected>Not decided" in section and 'value="pa" selected' not in section  # an offer, never the answer


def test_one_answer_for_the_rest_and_one_of_its_own(shared):
    r = shared.page.post("/inventory/assign", data={f"doc-{d}": "pb" if n == "hers" else "" for n, d in shared.ids.items()} | {"rest": "pa"}, headers=POST)
    assert r.headers["location"] == "/inventory?msg=assigned"
    assert _whose(shared) == {"one": "pa", "two": "pa", "three": "pa", "hers": "pb"}
    assert "Already decided: 4 file(s)" in shared.page.get("/inventory").text


def test_a_folder_of_one_persons_papers_only_isnt_asked_about(shared):
    page = shared.page.get("/inventory").text
    assert f"No, only {HER}'s papers go in there" in page
    r = shared.page.post("/inventory/one-persons", data={"root": "hh1"}, headers=POST)
    assert r.headers["location"] == "/inventory?msg=folder_saved" and set(_whose(shared).values()) == {"pb"}
    assert 'own_folders = ["hh1"]' in (shared.data_root / "private" / "profiles.toml").read_text(encoding="utf-8")
    r = shared.page.post("/inventory/one-persons", data={"root": "hh1"}, headers=POST)  # settled already
    assert r.headers["location"] == "/inventory?msg=folder_failed"
    # Her father's profile is edited: hers keeps the answer.
    assert setup_page.save_profile(shared.data_root, "pa", {"display_name": DAD, "birth_date": "1948-03-03"}) in (True, False)
    assert set(_whose(shared).values()) == {"pb"}


def test_somebody_who_ticked_one_person_for_a_folder_isnt_asked(fx):
    _profiles(fx.data_root, hers="[]")
    setup_page.give_folder(fx.data_root, fx.cfg, "hh1", ["pb"])
    assert inventory.root_owners(fx.data_root) == {"hh1": ["pb"]}


def test_a_paper_already_read_stays_where_it_is_when_a_person_is_added(shared):
    _profiles(shared.data_root, more='own_folders = ["hh1"]\n')
    assert _note(shared, "hers").staged == 1
    _profiles(shared.data_root)
    assert _whose(shared) == {"one": None, "two": None, "three": None, "hers": "pb"}
    review.dismiss(shared.data_root, "pb", shared.ids["hers"], "desktop")
    assert _whose(shared)["hers"] == "pb"  # it isn't new again


def test_the_new_papers_page_warns_before_a_paper_is_sent(shared):
    shared.page.post("/inventory/assign", data={f"doc-{d}": "pb" for d in shared.ids.values()}, headers=POST)
    from diagnoser import sending
    sending.set_authors(shared.data_root, dict.fromkeys(shared.ids.values(), "provider"))
    page = shared.page.get("/setup/run/extract").text
    assert "3 paper(s) may be somebody else's." in page and "before you send them" in page
    assert page.count("<strong>Look first:</strong> The name on this paper has the same surname as") == 3
    assert f"It could be {DAD}'s." in page or f"It could be {DAD}&#39;s." in page
    assert f'/inventory?move={shared.ids["one"]}#picked' in page
    moving = shared.page.get(f"/inventory?move={shared.ids['one']}").text
    assert f'value="{shared.ids["one"]}" aria-label="Move one.md" checked' in moving and 'id="picked"' in moving
    shared.page.post("/inventory/move", data={"pick": [shared.ids["one"], shared.ids["two"], shared.ids["three"]], "to": "pa"}, headers=POST)
    assert "may be somebody else's" not in shared.page.get("/setup/run/extract").text


def test_papers_move_before_and_after_they_were_read_and_back(shared):
    root, ids = shared.data_root, shared.ids
    shared.page.post("/inventory/assign", data={f"doc-{d}": "pb" for d in ids.values()}, headers=POST)
    assert _note(shared, "one").staged == 1
    staged = json.loads(review.staging_path(root, "pb", ids["one"]).read_text(encoding="utf-8"))
    assert staged["paper_name"]["like"] == ["pa"]

    r = shared.page.post("/inventory/move", data={"to": "pa"}, headers=POST)
    assert r.headers["location"] == "/inventory?msg=papers_unpicked#files"
    r = shared.page.post("/inventory/move", data={"pick": [ids["one"], ids["two"]], "to": "pa"}, headers=POST)
    assert r.headers["location"] == "/inventory?msg=papers_moved"
    assert _whose(shared) == {"one": "pa", "two": "pa", "three": "pb", "hers": "pb"}
    assert not review.staging_path(root, "pb", ids["one"]).exists()
    theirs = json.loads(review.staging_path(root, "pa", ids["one"]).read_text(encoding="utf-8"))
    assert theirs["status"] == "staged" and "paper_name" not in theirs and theirs["moved_from"]["profile"] == "pb"
    assert (shared.cfg.raw_roots["hh1"] / "one.md").exists()

    r = shared.page.post("/inventory/move", data={"pick": [ids["one"], ids["two"]], "to": "pb"}, headers=POST)
    assert _whose(shared)["one"] == _whose(shared)["two"] == "pb"
    assert json.loads(review.staging_path(root, "pb", ids["one"]).read_text(encoding="utf-8")) == staged


def test_nobody_outside_the_household_gets_a_paper(shared):
    assert not_mine.give(shared.data_root, {shared.ids["one"]: "zz", "0" * 16: "pa"}, "desktop") == (0, 0, [])
    assert _whose(shared)["one"] is None


def test_the_practice_household_isnt_asked_again(fx):
    owners = inventory.root_owners(fx.data_root)
    assert owners == {"pa1": ["pa"], "pb1": ["pb"], "hh1": ["pa", "pb"]} and owners.nobody_said == {} and fixtures.OWNER
