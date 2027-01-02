"""Two people's papers in one folder that only one of them listed: each new paper waits for "whose is it?", with the
printed name beside the question; and a paper goes to the other person at any time, read or not."""

import json
import re
import sqlite3

import pymupdf
import pytest

from diagnoser import (
    cli, extract, fixtures, inventory, keystore, not_mine, rebuild, review_files, review_save, review_screen,
    sending, setup_add_person, setup_papers, setup_people, setup_reading, transcribe, whose_peek,
)
from diagnoser.errors import UserError
from conftest import confirm_settings
from test_add_new_papers import POST, _client, _scan
from test_review import _form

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
    _, preview = setup_papers.select_extract_candidates(shared.cfg, text_as_note=True)
    assert preview.files == [] and preview.skipped[setup_papers.NO_PERSON] == 4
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
    assert setup_people.save_profile(shared.data_root, "pa", {"display_name": DAD, "birth_date": "1948-03-03"}) in (True, False)
    assert set(_whose(shared).values()) == {"pb"}


def test_somebody_who_ticked_one_person_for_a_folder_isnt_asked(fx):
    _profiles(fx.data_root, hers="[]")
    setup_add_person.give_folder(fx.data_root, fx.cfg, "hh1", ["pb"])
    assert inventory.root_owners(fx.data_root) == {"hh1": ["pb"]}


def test_a_paper_already_read_stays_where_it_is_when_a_person_is_added(shared):
    _profiles(shared.data_root, more='own_folders = ["hh1"]\n')
    assert _note(shared, "hers").staged == 1
    _profiles(shared.data_root)
    assert _whose(shared) == {"one": None, "two": None, "three": None, "hers": "pb"}
    review_save.dismiss(shared.data_root, "pb", shared.ids["hers"], "desktop")
    assert _whose(shared)["hers"] == "pb"  # it isn't new again


def test_the_new_papers_page_warns_before_a_paper_is_sent(shared):
    shared.page.post("/inventory/assign", data={f"doc-{d}": "pb" for d in shared.ids.values()}, headers=POST)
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
    staged = json.loads(review_files.staging_path(root, "pb", ids["one"]).read_text(encoding="utf-8"))
    assert staged["paper_name"]["like"] == ["pa"]

    r = shared.page.post("/inventory/move", data={"to": "pa"}, headers=POST)
    assert r.headers["location"] == "/inventory?msg=papers_unpicked#files"
    r = shared.page.post("/inventory/move", data={"pick": [ids["one"], ids["two"]], "to": "pa"}, headers=POST)
    assert r.headers["location"] == "/inventory?msg=papers_moved"
    assert _whose(shared) == {"one": "pa", "two": "pa", "three": "pb", "hers": "pb"}
    assert not review_files.staging_path(root, "pb", ids["one"]).exists()
    theirs = json.loads(review_files.staging_path(root, "pa", ids["one"]).read_text(encoding="utf-8"))
    assert theirs["status"] == "staged" and "paper_name" not in theirs and theirs["moved_from"]["profile"] == "pb"
    assert (shared.cfg.raw_roots["hh1"] / "one.md").exists()

    r = shared.page.post("/inventory/move", data={"pick": [ids["one"], ids["two"]], "to": "pb"}, headers=POST)
    assert _whose(shared)["one"] == _whose(shared)["two"] == "pb"
    assert json.loads(review_files.staging_path(root, "pb", ids["one"]).read_text(encoding="utf-8")) == staged


def test_nobody_outside_the_household_gets_a_paper(shared):
    assert not_mine.give(shared.data_root, {shared.ids["one"]: "zz", "0" * 16: "pa"}, "desktop") == not_mine.Given()
    assert _whose(shared)["one"] is None


def test_the_practice_household_isnt_asked_again(fx):
    owners = inventory.root_owners(fx.data_root)
    assert owners == {"pa1": ["pa"], "pb1": ["pb"], "hh1": ["pa", "pb"]} and owners.nobody_said == {} and fixtures.OWNER


def _all_hers(fx):
    fx.page.post("/inventory/assign", data={f"doc-{d}": "pb" for d in fx.ids.values()}, headers=POST)


def _check(fx, name, profile="pb", **more):
    root, doc = fx.data_root, fx.ids[name]
    form = _form(review_screen.screen(root, profile, doc)) | {"authored_by": "provider", "whose": "mine", "doc_type": "letter"} | more
    review_save.verify(root, profile, doc, form, "desktop")
    return review_files.verified_path(root, profile, doc).read_bytes()


def test_a_moved_paper_that_is_read_again_still_goes_back_as_it_was(shared):
    root, doc = shared.data_root, shared.ids["one"]
    _all_hers(shared)
    _note(shared, "one")
    checked = _check(shared, "one", doc_date="2025-03-09")
    shared.page.post("/inventory/move", data={"pick": [doc], "to": "pa"}, headers=POST)
    r = shared.page.post(f"/review/pa/{doc}/reextract", headers=POST)
    assert r.headers["location"].endswith("msg=reextracted")
    r = shared.page.post("/inventory/move", data={"pick": [doc], "to": "pb"}, headers=POST)
    assert r.headers["location"] == "/inventory?msg=papers_back" and "as they were" in shared.page.get(r.headers["location"]).text
    assert review_files.verified_path(root, "pb", doc).read_bytes() == checked and not review_files.staging_path(root, "pa", doc).exists()


def test_a_paper_taken_out_isnt_read_again_over_what_was_checked(shared):
    root, doc = shared.data_root, shared.ids["one"]
    _all_hers(shared)
    _note(shared, "one")
    checked = _check(shared, "one")
    not_mine.take_out(root, "pb", doc, "desktop")
    rep = _note(shared, "one")
    assert rep.staged == 0 and "taken out of pb's records" in next(iter(rep.skipped))
    r = shared.page.post("/inventory/assign", data={f"doc-{d}": "pb" for d in shared.ids.values()}, headers=POST)
    assert r.headers["location"] == "/inventory?msg=unchanged" and not_mine.holder(root, doc) == ""  # an answer sent along isn't one
    r = shared.page.post("/inventory/move", data={"pick": [doc], "to": "pb"}, headers=POST)  # ticked for it: it goes back in
    assert r.headers["location"] == "/inventory?msg=papers_back"
    assert review_files.verified_path(root, "pb", doc).read_bytes() == checked


def test_a_file_error_at_one_paper_leaves_no_old_database_for_the_others(shared, monkeypatch):
    root, ids = shared.data_root, shared.ids
    _all_hers(shared)
    _note(shared, "one", "two")
    _check(shared, "one"), _check(shared, "two")
    rebuild.run_rebuild(shared.ctx, shared.cfg)
    real = not_mine._Steps.remove
    monkeypatch.setattr(not_mine._Steps, "remove", lambda self, path: (_ for _ in ()).throw(PermissionError(13, "held")) if path.stem == ids["two"] else real(self, path))
    r = shared.page.post("/inventory/move", data={"pick": [ids["one"], ids["two"]], "to": "pa"}, headers=POST)
    assert r.headers["location"] == "/inventory?msg=papers_partly"
    page = shared.page.get(r.headers["location"]).text
    assert "couldn&#39;t be written just now" in page or "couldn't be written just now" in page
    conn = sqlite3.connect(shared.ctx.cache_db)
    try:
        held = dict(conn.execute("SELECT doc_id, token || ' ' || status FROM documents JOIN profiles USING (profile_id)"))
    finally:
        conn.close()
    assert held[ids["one"]] == "pa staged" and held[ids["two"]] == "pb verified"
    assert not_mine.holder(root, ids["one"]) == "pa" and not_mine.holder(root, ids["two"]) == "pb"


def test_a_person_added_to_someone_who_lived_alone_here_has_the_question_put(fx):
    path = fx.data_root / "private" / "profiles.toml"
    path.write_text('[profiles.pa]\ndisplay_name = "A"\nraw_roots = []\n', encoding="utf-8")
    setup_add_person.give_folder(fx.data_root, fx.cfg, "hh1", ["pa"])
    assert "own_folders" not in path.read_text(encoding="utf-8")  # nobody else was there to be left unticked
    setup_add_person.add_profile(fx.data_root, fx.cfg, {"display_name": "Dad"})
    assert inventory.root_owners(fx.data_root).nobody_said == {"hh1": "pa"}


def _slow(monkeypatch):
    """Two seconds go by between any two looks at the clock."""
    now = [0.0]

    def clock():
        now[0] += 2
        return now[0]

    whose_peek._seen.clear()
    monkeypatch.setattr(whose_peek.time, "monotonic", clock)


def test_papers_there_was_no_time_to_look_at_are_named_and_looked_at_before_any_is_sent(shared, monkeypatch):
    _all_hers(shared)
    sending.set_authors(shared.data_root, dict.fromkeys(shared.ids.values(), "provider"))
    monkeypatch.setattr(keystore, "has_gemini_key", lambda: True)  # without one, the page offers no button for a PDF
    _slow(monkeypatch)
    page = shared.page.get("/setup/run/extract").text
    left = int(re.search(r'id="whose-left"[^>]*><strong>(\d+) paper', page).group(1))
    told = page.count("<strong>Look first:</strong>")
    assert left > 0 and told < 3 and "are looked at first, on this computer" in page

    def fields(page):
        return {n: re.search(rf'name="{n}" value="([^"]*)"', page).group(1) for n in ("shown_pages", "shown_files", "shown_second_model", "shown_doubts")}

    def press(page):
        f = fields(page)
        shown = setup_reading.parse_shown(f["shown_pages"], f["shown_second_model"], f["shown_files"], doubts=f["shown_doubts"])
        monkeypatch.setattr(extract, "run_extract", lambda *a, **k: pytest.fail("papers were sent"))
        setup_reading.run_extract_action(shared.state, shared.cfg, object(), shown=shown)

    with pytest.raises(UserError, match="may be somebody else's, and the page you started from didn't say so yet"):
        press(page)
    page = shared.page.get("/setup/run/extract").text  # it looked at all of them
    assert "haven't been looked at yet" not in page and page.count("<strong>Look first:</strong>") == 3
    with pytest.raises(pytest.fail.Exception, match="papers were sent"):  # the person saw the reminder and goes on
        press(page)


def test_inventory_says_how_many_names_it_had_no_time_to_look_at(shared, monkeypatch):
    _slow(monkeypatch)
    assert "haven't been looked at yet for the name printed on them" in shared.page.get("/inventory").text


def test_the_command_line_counts_the_papers_that_may_be_somebody_elses_before_it_sends_them(shared, run, monkeypatch):
    inv = _inv(shared)
    for e in inv.entries.values():
        e.profile, e.author = "pb", "provider"
    inventory.write(shared.cfg, inv)
    monkeypatch.setattr(sending, "blocked", lambda *a, **k: None)
    confirm_settings(shared)
    dads, sent = sorted(shared.ids[n] for n in ("one", "two", "three")), []
    code, dry, err = run(shared.ctx, "extract", "--all", "--dry-run")
    assert code == 0, err
    fake = transcribe.FakeTranscriber({}, model="fake")
    monkeypatch.setattr(cli, "make_transcriber", lambda: fake)
    monkeypatch.setattr(extract, "run_extract", lambda *a, **k: sent.append(a) or extract.ExtractReport())
    code, real, err = run(shared.ctx, "extract", "--all", "--yes")
    assert code == 0 and len(sent) == 1, err
    for said in (dry, real):
        assert "3 of these may be somebody else's" in said and "Nothing is skipped" in said
        assert sorted(ln.strip() for ln in said.splitlines() if ln.startswith("    ") and ln.strip() in shared.ids.values()) == dads
        assert not any(w in said for name in (DAD, HER) for w in name.split())
