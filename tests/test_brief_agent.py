"""`brief show` and `brief questions`, the agents' side of the brief (PLAN §4.5, §7 Leaks)."""

import json
from datetime import date
from pathlib import Path

import pytest
from conftest import confirm_settings
from test_brief import TODAY, _ev, _fake_pdf, _lab, _log, _profiles, _verified

from diagnoser import agent_scrub, brief, brief_agent, regimen
from diagnoser.dates import day_words
from diagnoser.errors import UserError
from diagnoser.fixtures import ADDRESS, EMAIL, MRN, OWNER, PHONE, SPOUSE, SSN, write_demo_history
from diagnoser.rebuild import run_rebuild

QUESTIONS = ["Is the LDL trend worth a repeat?", "Should the vitamin D dose change?", "When is the next check due?"]
BORN = "1979-04-17"
BIRTH_TEXTS = [
    "1979-04-17", "04/17/1979", "4/17/1979", "04/17/79", "April 17, 1979", "17 Apr 1979", "17/04/1979", "17.04.1979", "17-04-1979",
    "17-Apr-1979", "17-APR-1979", "17-Apr-79", "17Apr1979", "1979-04-17T00:00:00", "Apr. 17, 1979", "April 17th, 1979", "April 17,1979",
    "17th of April 1979", "April 17 '79", "04\u00a017\u00a01979", "4 - 17 - 1979", "1979\u201104\u201117", "1979 Apr 17", "19790417", "04171979",
    "April 17 ’79", "April 17th of 1979", "April the 17th, 1979", "1979-Apr-17T00:00", "17.04.79", "17 / 04 / 79",
]


@pytest.fixture
def bfx(fx):
    write_demo_history(fx)
    _log(fx)
    run_rebuild(fx.ctx, fx.cfg)
    return fx


@pytest.fixture
def leaky(bfx):
    """Every free-text field the brief shows carries an identifier that slipped past earlier scrubbing, and
    private/profiles.toml holds a printed name and birth date that identities.json doesn't list."""
    _profiles(bfx, f'brief_name = "Zephyrine Quillfeather"\nbirth_date = {BORN}')
    _ev(bfx, regimen.ADDED, "2026-01-02T09:00:00Z", item_id="it-00000000000000c3", name=f"{OWNER} mix", item_kind="supplement")
    _ev(bfx, regimen.STARTED, "2026-01-02T09:01:00Z", item_id="it-00000000000000c3", date="2020", precision="year", dose_amount=1,
        dose_unit="drop", frequency={"per_day": 1, "text": f"as {SPOUSE} says, call {PHONE}"})
    _verified(bfx, "e000000000000001",
              lab_results=[_lab(f"Enzyme {MRN}", 500, 30, 400)],
              allergies=[{"substance": "Synthetic allergen", "reaction": f"seen by Zephyrine on {t}", "basis": "clinician", "page": 1}
                         for t in BIRTH_TEXTS],
              follow_ups=[{"page": 1, "text": f"Quillfeather of {ADDRESS}, {SSN}, {EMAIL}", "due_by": "2020-01-01"}])
    run_rebuild(bfx.ctx, bfx.cfg)
    import sqlite3

    conn = sqlite3.connect(bfx.ctx.cache_db)
    conn.execute("INSERT INTO issues (issue_id, profile_id, title, body_site, onset, status, source) "
                 "VALUES ('is-1', 1, ?, 'left zindle', '2025-01-10', 'active', 'page')", (f"Zindle pain, {OWNER}, born {BORN}",))
    conn.commit()
    conn.close()
    return bfx


def _no_leak(fx, text):
    low = text.lower()
    for s in [*fx.planted, "Zephyrine", "Quillfeather", *BIRTH_TEXTS, str(fx.base), str(fx.base).replace("\\", "/")]:
        assert s.lower() not in low, f"printed: {s!r}"


# ---- show ----------------------------------------------------------------------------------


def test_show_prints_the_brief_as_render_would_save_it(bfx, run, monkeypatch):
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    confirm_settings(bfx)
    code, out, err = run(bfx.ctx, "brief", "show", "pa")
    assert code == 0, err
    shown = json.loads(out)
    assert [r["name"] for r in shown["sections"]["labs"]["rows"]] == ["LDL cholesterol"]
    assert not (bfx.data_root / "exports" / "pa").exists()  # show writes nothing
    path, _ = brief.render(bfx.cfg, bfx.ctx.cache_db, "pa", shown["generated"])
    kept = json.loads((path.parent / brief.INPUT).read_text(encoding="utf-8"))
    assert kept.pop(brief.FOR_AGENTS) == shown and kept == shown | {"brief_pages": 1}
    code, out, err = run(bfx.ctx, "brief", "show", "pa", shown["generated"])
    assert code == 0 and json.loads(out) == shown, err


def test_show_never_prints_what_render_puts_in_the_pdf(leaky, run, monkeypatch):
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    confirm_settings(leaky)
    path, _ = brief.render(leaky.cfg, leaky.ctx.cache_db, "pa", TODAY)
    page = (path.parent / brief.HTML).read_text(encoding="utf-8")
    for s in ("Zephyrine Quillfeather", BORN, OWNER, SPOUSE, MRN, SSN):
        assert s in page  # the test would prove nothing if the page didn't hold them
    for argv in (["pa"], ["pa", TODAY]):
        code, out, err = run(leaky.ctx, "brief", "show", *argv)
        assert code == 0, err
        _no_leak(leaky, out + err)
        s = json.loads(out)["sections"]
        assert s["issues"]["rows"][0]["title"].startswith("Zindle pain, [redacted]")
        assert s["labs"]["rows"] and s["allergies"]["rows"] and s["open_loops"]["rows"]
        labs = {r["name"]: r["value"] for r in s["labs"]["rows"]}
        assert labs["LDL cholesterol"] == "112" and labs["Enzyme [redacted]"] == "500"  # values stay


def test_show_masks_the_other_profiles_name_too(bfx, run):
    (bfx.data_root / "private" / "identities.json").write_text('{"version": 1, "profiles": {}}', encoding="utf-8")  # only profiles.toml knows the names now
    _verified(bfx, "e000000000000001", follow_ups=[{"page": 1, "text": f"Ask {SPOUSE}", "due_by": "2020-01-01"}])
    run_rebuild(bfx.ctx, bfx.cfg)
    confirm_settings(bfx)
    code, out, err = run(bfx.ctx, "brief", "show", "pa")
    assert code == 0 and "Ask [redacted]" in out and "Samplewood" not in out + err


def test_the_scrubber_knows_a_short_name_in_any_order_and_leaves_other_text(bfx):
    _profiles(bfx, f'brief_name = "Jo Li"\nbirth_date = {BORN}')
    scrub = agent_scrub.for_agents(bfx.data_root)
    for text in ("Jo Li", "Jo  Li", "Jo\u00a0Li", "Li, Jo", "LI,JO", "li jo"):
        assert scrub(f"seen: {text}.") == "seen: [redacted].", text
    for text in ("Jo", "Joli", "1979-04-18", "1979", "April 1979", "4.17", "17 April 2019", "1979-04-170", "Lipid 4 of 17", "114/17/1979"):
        assert scrub(text) == text


def test_the_scrubber_masks_a_listed_email_or_id_whole_and_keeps_a_range(bfx):
    _profiles(bfx, "brief_name = \"Jo-Li O'Wu\"\nbirth_date = 1980-03-05")
    path = bfx.data_root / "private" / "identities.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    person = next(iter(data["profiles"].values()))
    person["emails"], person["identifiers"] = ["jo.li@example.com"], ["19800305-1234"]
    path.write_text(json.dumps(data), encoding="utf-8")
    scrub = agent_scrub.for_agents(bfx.data_root)
    for text in ("jo.li@example.com", "jo.li.owu@example.org", "19800305-1234", "Jo Li O’Wu", "O'Wu, Jo-Li", "3-5-80", "5.3.80"):
        assert scrub(f"see {text}.") == "see [redacted].", text
    for text in ("3.5-80", "3.5-80.2", "80-3.5", "3.5 - 80", "range 3 5 80", "1.3.5.80"):
        assert scrub(text) == text


def test_the_json_keys_stay_whatever_the_name(bfx, run):
    _profiles(bfx, 'brief_name = "Label Page"')
    confirm_settings(bfx)
    code, out, _ = run(bfx.ctx, "brief", "show", "pa")
    data = json.loads(out)
    assert code == 0 and data["cited"] and all({"label", "doc_id", "page"} == set(c) for c in data["cited"])


@pytest.mark.parametrize("text", ["[profiles.pa\n", None])
def test_show_refuses_when_profiles_toml_cannot_be_read(bfx, run, text):
    confirm_settings(bfx)
    path = bfx.data_root / "private" / "profiles.toml"
    path.unlink() if text is None else path.write_text(text, encoding="utf-8")
    code, out, err = run(bfx.ctx, "brief", "show", "pa")
    assert code == 2 and not out and "nothing can be pseudonymized" in err


@pytest.mark.parametrize(("argv", "says"), [
    (["pa", "2020-01-01"], "no brief was rendered"), (["pa", "../../private"], "YYYY-MM-DD"), (["../pa"], "profile token"),
    (["zz"], "no profile with that token"), ([], "profile token"), (["pa", TODAY, "x"], "profile token"), (["pa", "--question", "Why?"], "questions` only"),
])
def test_show_refuses_bad_arguments(bfx, run, argv, says):
    confirm_settings(bfx)
    code, out, err = run(bfx.ctx, "brief", "show", *argv)
    assert code == 2 and not out and says in err


@pytest.mark.parametrize("text", ["{", "[]", '{"kind": "brief", "profile": "pb"}'])
def test_show_refuses_a_saved_brief_that_is_not_one(bfx, text):
    folder = brief.export_dir(bfx.data_root, "pa", TODAY)
    folder.mkdir(parents=True)
    (folder / brief.INPUT).write_text(text, encoding="utf-8")
    with pytest.raises(UserError, match="brief.json"):
        brief_agent.show(bfx.data_root, bfx.ctx.cache_db, "pa", TODAY)


@pytest.mark.parametrize("argv", [["show", "pa"], ["questions", "pa", "--question", "Why?"]])
def test_both_refuse_until_settings_are_confirmed(bfx, run, argv):
    code, out, err = run(bfx.ctx, "brief", *argv)
    assert code == 3 and not out and "model-training" in err
    assert not (bfx.data_root / "exports" / "pa").exists()


# ---- questions -------------------------------------------------------------------------------


def _ask(qs):
    return [a for q in qs for a in ("--question", q)]


def test_drafted_questions_reach_the_next_brief(bfx, run, monkeypatch):
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    confirm_settings(bfx)
    code, out, err = run(bfx.ctx, "brief", "questions", "pa", *_ask(QUESTIONS))
    assert code == 0 and "Saved 3 drafted question(s) for profile pa" in out, err
    assert not any(q in out + err for q in QUESTIONS)
    code, out, _ = run(bfx.ctx, "brief", "show", "pa")
    section = json.loads(out)["sections"]["questions"]
    assert [r["text"] for r in section["rows"]] == QUESTIONS and section["placeholder"] is False
    path, n = brief.render(bfx.cfg, bfx.ctx.cache_db, "pa", section["drafted"])
    html = (path.parent / brief.HTML).read_text(encoding="utf-8")
    assert n["questions"] == 3 and f"drafted {day_words(section['drafted'])}" in html
    assert [html.index(q) for q in QUESTIONS] == sorted(html.index(q) for q in QUESTIONS)
    # The other profile's brief never takes them.
    assert brief_agent.latest(bfx.data_root, "pb", TODAY) is None


def test_the_newest_draft_wins_and_a_broken_one_prints_nothing(bfx):
    for day, q in (("2026-11-01", "Old one?"), ("2026-11-20", "New one?"), ("2026-12-25", "Future one?")):
        brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", [q, *QUESTIONS], day)
    got = brief_agent.latest(bfx.data_root, "pa", "2026-11-20")
    assert got == {"drafted": "2026-11-20", "questions": ["New one?", *QUESTIONS]}
    (brief.export_dir(bfx.data_root, "pa", "2026-11-20") / brief_agent.DRAFT).write_text('{"profile": "pa", "questions": "x"}', encoding="utf-8")
    assert brief_agent.latest(bfx.data_root, "pa", TODAY) is None
    b = brief.current(bfx.data_root, bfx.ctx.cache_db, "pa", TODAY)
    assert b["sections"]["questions"]["placeholder"]


OWN = ["Ask about evening fatigue", "Recheck the thyroid panel"]


def _file(fx, day, name):
    return brief.export_dir(fx.data_root, "pa", day) / name


def test_the_owners_questions_and_a_draft_are_both_kept_whichever_is_saved_last(bfx):
    day = "2026-11-20"
    brief_agent.save_owner_questions(bfx.data_root, "pa", OWN, day)
    brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", QUESTIONS, day)
    both = {"drafted": None, "questions": [*OWN, *(f"{q} (drafted {day})" for q in QUESTIONS)]}
    assert brief_agent.latest(bfx.data_root, "pa", day) == both
    brief_agent.save_owner_questions(bfx.data_root, "pa", OWN, day)  # and the other way round
    assert brief_agent.latest(bfx.data_root, "pa", day) == both
    html = brief.render_html(brief.current(bfx.data_root, bfx.ctx.cache_db, "pa", day))
    assert all(q in html for q in OWN + QUESTIONS) and f"<small>drafted {day}</small>" not in html

    # A newer draft doesn't hide the owner's: theirs stay first, and five print.
    newer = ["Newer one?", "Newer two?", "Newer three?", "Newer four?"]
    brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", newer, day)
    got = brief_agent.latest(bfx.data_root, "pa", day)["questions"]
    assert got == [*OWN, *(f"{q} (drafted {day})" for q in newer[:3])]
    assert brief_agent.not_printed(bfx.data_root, "pa", newer, day) == 1
    page = brief_agent.for_page(bfx.data_root, "pa", day)
    assert page["own"] == OWN and [r["prints"] for r in page["draft"]["rows"]] == [True, True, True, False]


def test_an_owners_list_saved_before_it_had_its_own_file_is_read_and_never_written_over(bfx):
    day = "2026-11-20"
    _old_version(bfx, "2026-11-01", "agent", ["An older draft?", *QUESTIONS[:2]])
    legacy = _old_version(bfx, day, "owner", OWN)
    before = legacy.read_bytes()
    # As before: the owner's alone, with no drafted day, and the older draft stays hidden.
    assert brief_agent.latest(bfx.data_root, "pa", day) == {"drafted": None, "questions": OWN}
    brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", QUESTIONS, day)
    assert legacy.read_bytes() == before
    assert brief_agent.latest(bfx.data_root, "pa", day)["questions"] == [*OWN, *(f"{q} (drafted {day})" for q in QUESTIONS)]


def _old_version(fx, day, by, questions):
    """`questions.json` as a computer still on the earlier version writes it."""
    path = _file(fx, day, brief_agent.OLD)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"kind": "brief_questions", "profile": "pa", "drafted": day, "by": by, "questions": questions}),
                    encoding="utf-8")
    return path


def _locked(monkeypatch, name):
    """Files of this name are there and can't be opened, as one a sync tool holds."""
    real = Path.read_bytes

    def read(path):
        if path.name == name:
            raise PermissionError(13, "held by another program")
        return real(path)

    monkeypatch.setattr(Path, "read_bytes", read)


def test_the_newer_of_the_two_versions_lists_prints_and_neither_is_destroyed(bfx):
    day = "2026-11-20"
    brief_agent.save_owner_questions(bfx.data_root, "pa", ["Saved here first"], day)
    other = _old_version(bfx, day, "owner", OWN)  # the other computer, later the same day
    assert brief_agent.latest(bfx.data_root, "pa", day)["questions"] == OWN
    brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", QUESTIONS, day)
    assert brief_agent.latest(bfx.data_root, "pa", day)["questions"][:2] == OWN
    assert json.loads(other.read_text(encoding="utf-8"))["questions"] == OWN

    brief_agent.save_owner_questions(bfx.data_root, "pa", ["Saved here last"], day)
    assert brief_agent.latest(bfx.data_root, "pa", day)["questions"][0] == "Saved here last"
    _old_version(bfx, day, "owner", ["And the other one again"])
    assert brief_agent.latest(bfx.data_root, "pa", day)["questions"][0] == "And the other one again"

    # The other version's draft, made after ours on the same day, is the newer draft.
    _old_version(bfx, day, "agent", ["Theirs one?", "Theirs two?", "Theirs three?"])
    assert [r["text"] for r in brief_agent.for_page(bfx.data_root, "pa", day)["draft"]["rows"]] == [
        "Theirs one?", "Theirs two?", "Theirs three?"]


@pytest.mark.parametrize("damage", ["broken", "not this profile's", "not a list", "locked"])
def test_an_owners_list_that_cant_be_read_is_never_written_over(bfx, monkeypatch, damage):
    brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", QUESTIONS, "2026-11-10")
    seen = brief_agent.for_page(bfx.data_root, "pa", "2026-11-10")["draft"]["id"]
    brief_agent.save_owner_questions(bfx.data_root, "pa", OWN, "2026-11-20")
    path = _file(bfx, "2026-11-20", brief_agent.OWNER)
    if damage == "broken":
        path.write_text('{"profile": "pa", "questions": [', encoding="utf-8")
    elif damage == "not this profile's":
        path.write_text(path.read_text(encoding="utf-8").replace('"pa"', '"pb"'), encoding="utf-8")
    elif damage == "not a list":
        path.write_text('{"profile": "pa", "questions": "x"}', encoding="utf-8")
    before = path.read_bytes()
    if damage == "locked":
        _locked(monkeypatch, brief_agent.OWNER)

    for day in ("2026-11-20", TODAY):
        with pytest.raises(brief_agent.Unreadable, match="exports/pa/2026-11-20-brief/owner-questions.json can't be read"):
            brief_agent.set_draft_aside(bfx.data_root, "pa", seen, day)
        with pytest.raises(brief_agent.Unreadable, match="can't be read"):
            brief_agent.save_owner_questions(bfx.data_root, "pa", ["Something else"], day)
    monkeypatch.undo()
    assert path.read_bytes() == before and not _file(bfx, TODAY, brief_agent.OWNER).exists()
    if damage == "locked":
        _locked(monkeypatch, brief_agent.OWNER)
    page = brief_agent.for_page(bfx.data_root, "pa", TODAY)
    assert page["own"] == [] and page["draft"] is None and "owner-questions.json" in page["unread"]
    assert brief_agent.latest(bfx.data_root, "pa", TODAY) == {"drafted": None, "questions": [brief_agent.NOT_READ]}


def test_drafting_never_writes_over_a_list_from_the_earlier_version(bfx, run, monkeypatch):
    confirm_settings(bfx)
    old = _old_version(bfx, TODAY, "owner", OWN)
    before = old.read_bytes()
    _locked(monkeypatch, brief_agent.OLD)
    with pytest.raises(brief_agent.Unreadable):
        brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", QUESTIONS, TODAY)
    monkeypatch.undo()
    old.write_text("half a file", encoding="utf-8")  # or damaged
    brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", QUESTIONS, TODAY)
    assert old.read_text(encoding="utf-8") == "half a file"
    old.write_bytes(before)  # and once it is whole again it is there to read
    assert brief_agent.latest(bfx.data_root, "pa", TODAY)["questions"][:2] == OWN


@pytest.mark.parametrize("own_day, old_day", [(None, TODAY), ("2026-11-20", "2026-11-22"), ("2026-11-20", "2026-11-20")])
def test_a_damaged_file_that_may_be_the_owners_newest_list_is_said_not_skipped(bfx, own_day, old_day):
    if own_day:
        brief_agent.save_owner_questions(bfx.data_root, "pa", ["Mine, from before?"], own_day)
    old = _old_version(bfx, old_day, "owner", OWN)
    old.write_bytes(old.read_bytes()[:40])  # cut short on the other computer
    brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", QUESTIONS, TODAY)
    page = brief_agent.for_page(bfx.data_root, "pa", TODAY)
    assert "/questions.json can't be read" in page["unread"] and page["own"] == [] and page["draft"] is None
    assert brief_agent.latest(bfx.data_root, "pa", TODAY)["questions"] == [brief_agent.NOT_READ]
    with pytest.raises(brief_agent.Unreadable):
        brief_agent.save_owner_questions(bfx.data_root, "pa", ["New?"], TODAY)
    old.unlink()  # moved away, as the page says
    brief_agent.save_owner_questions(bfx.data_root, "pa", ["New?"], TODAY)
    assert brief_agent.latest(bfx.data_root, "pa", TODAY)["questions"][0] == "New?"


def test_a_damaged_file_older_than_the_owners_list_changes_nothing(bfx):
    _old_version(bfx, "2026-11-20", "owner", OWN).write_text("half a file", encoding="utf-8")
    path = _file(bfx, "2026-11-21", brief_agent.OWNER)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"kind": "brief_questions", "profile": "pa", "drafted": "2026-11-21", "by": "owner", "questions": ["Later?"]}), encoding="utf-8")
    assert brief_agent.latest(bfx.data_root, "pa", TODAY) == {"drafted": None, "questions": [], "waiting": 1}
    assert brief_agent.latest(bfx.data_root, "pa", "2026-11-21")["questions"] == ["Later?"]


def test_setting_a_draft_aside_keeps_both_lists_of_that_day(bfx):
    brief_agent.save_owner_questions(bfx.data_root, "pa", ["Mine, from here?"], TODAY)
    _old_version(bfx, TODAY, "owner", OWN)  # saved later on a computer with the version before
    brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", QUESTIONS, TODAY)
    brief_agent.set_draft_aside(bfx.data_root, "pa", brief_agent.for_page(bfx.data_root, "pa", TODAY)["draft"]["id"], TODAY)
    assert brief_agent.latest(bfx.data_root, "pa", TODAY) == {"drafted": None, "questions": OWN}
    assert "Mine, from here?" in _file(bfx, TODAY, brief_agent.OWNER).read_text(encoding="utf-8")


def test_drafting_says_when_the_owners_list_cant_be_read(bfx, run):
    confirm_settings(bfx)
    brief_agent.save_owner_questions(bfx.data_root, "pa", OWN)
    path = _file(bfx, date.today().isoformat(), brief_agent.OWNER)
    path.write_text("half a file", encoding="utf-8")
    code, out, err = run(bfx.ctx, "brief", "questions", "pa", *_ask(QUESTIONS))
    assert code == 0 and "None of these will print until this is fixed" in out and "owner-questions.json" in out, err
    assert not any(q in out + err for q in QUESTIONS + OWN) and path.read_text(encoding="utf-8") == "half a file"


def test_a_draft_set_aside_stays_off_until_a_different_one(bfx):
    brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", QUESTIONS, TODAY)
    seen = brief_agent.for_page(bfx.data_root, "pa", TODAY)["draft"]["id"]
    brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", ["Arrived since?", *QUESTIONS], TODAY)
    with pytest.raises(UserError, match="newer draft"):
        brief_agent.set_draft_aside(bfx.data_root, "pa", seen, TODAY)
    seen = brief_agent.for_page(bfx.data_root, "pa", TODAY)["draft"]["id"]
    brief_agent.set_draft_aside(bfx.data_root, "pa", seen, TODAY)
    assert brief_agent.latest(bfx.data_root, "pa", TODAY) is None
    brief_agent.save_owner_questions(bfx.data_root, "pa", OWN, TODAY)  # saving their own keeps it aside
    assert brief_agent.latest(bfx.data_root, "pa", TODAY) == {"drafted": None, "questions": OWN}
    brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", QUESTIONS, TODAY)
    assert len(brief_agent.latest(bfx.data_root, "pa", TODAY)["questions"]) == 5


def test_drafting_says_when_the_owners_questions_leave_no_room(bfx, run):
    confirm_settings(bfx)
    brief_agent.save_owner_questions(bfx.data_root, "pa", [f"Own point {n}" for n in range(1, 5)])
    code, out, err = run(bfx.ctx, "brief", "questions", "pa", *_ask(QUESTIONS))
    assert code == 0 and "Of these, 2 won't print" in out, err
    assert not any(q in out + err for q in QUESTIONS)


def test_a_question_is_escaped_on_the_page(bfx):
    brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", ["<script>bad()</script>?", *QUESTIONS], TODAY)
    html = brief.render_html(brief.current(bfx.data_root, bfx.ctx.cache_db, "pa", TODAY))
    assert "<script>" not in html and "&lt;script&gt;bad()" in html


@pytest.mark.parametrize(("questions", "says"), [
    ([], "3 to 5"), (QUESTIONS[:2], "3 to 5"), ([*QUESTIONS, "A?", "B?", "C?"], "3 to 5"),
    ([*QUESTIONS, "x" * 200 + "?"], "question 4 must be"), ([*QUESTIONS, "You have a condition."], "question 4 must end"),
    ([*QUESTIONS, QUESTIONS[0].upper()], "question 4 repeats"), ([*QUESTIONS, "Zero​width?"], "question 4 holds a control"),
    ([*QUESTIONS, "  ? "], "question 4 must be"),
])
def test_the_schema_refuses(bfx, run, questions, says):
    confirm_settings(bfx)
    code, out, err = run(bfx.ctx, "brief", "questions", "pa", *_ask(questions))
    assert code == 2 and not out and says in err
    assert not (bfx.data_root / "exports" / "pa").exists()


@pytest.mark.parametrize("bad", [OWNER, "Testperson", SPOUSE, MRN, SSN, EMAIL, ADDRESS, "(206) 555-0199", "Zephyrine", *BIRTH_TEXTS])
def test_a_question_with_an_identifier_is_refused_unquoted(leaky, run, bad):
    confirm_settings(leaky)
    code, out, err = run(leaky.ctx, "brief", "questions", "pa", *_ask([*QUESTIONS, f"Is {bad} right?"]))
    assert code == 2 and not out and "question 4 holds an identifier" in err
    assert bad.lower() not in err.lower()
    assert not (leaky.data_root / "exports" / "pa").exists()


@pytest.mark.parametrize("argv", [["zz", *_ask(QUESTIONS)], _ask(QUESTIONS), ["../pa", *_ask(QUESTIONS)]])
def test_questions_need_a_known_profile(bfx, run, argv):
    confirm_settings(bfx)
    code, out, err = run(bfx.ctx, "brief", "questions", *argv)
    assert code == 2 and not out and "profile" in err


def test_a_known_identifier_read_as_a_decimal_is_masked():
    from diagnoser.scrub import Scrubber

    assert brief_agent._clean({"a": [6105559876.0, 6105559876, 5.5, True]}, Scrubber(["6105559876"])) == {
        "a": ["[redacted]", "[redacted]", 5.5, True]}


def test_dose_after_day_month_is_not_masked_as_birth_date_and_space_dates_are():
    from diagnoser.agent_scrub import AgentScrubber

    s = AgentScrubber(["Jo A. Testperson"], ["1980-05-06", "1979-04-17"])
    assert s("take 6 May 80 mg daily") == "take 6 May 80 mg daily"
    assert s("born 6 May 80 in clinic") == "born [redacted] in clinic"
    assert s("born 04 17 79") == "born [redacted]"
    assert s("Jo Testperson and Testperson, Jo") == "[redacted] and [redacted]"


# ---- questions from an earlier day ----------------------------------------------------------------------------------


def _waiting(fx, today=TODAY):
    return {w["text"]: w["key"] for w in brief_agent.for_page(fx.data_root, "pa", today)["waiting"]}


def test_earlier_questions_print_only_once_kept_and_are_asked_about_again_later(bfx):
    day = "2026-11-20"
    brief_agent.save_owner_questions(bfx.data_root, "pa", OWN, day)
    brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", QUESTIONS, day)
    b = brief.current(bfx.data_root, bfx.ctx.cache_db, "pa", TODAY)
    html = brief.render_html(b)
    assert not any(q in html for q in OWN + QUESTIONS)
    assert b["sections"]["questions"]["waiting"] == 5 and b["sections"]["questions"]["placeholder"]

    ask = _waiting(bfx)
    assert list(ask) == OWN + QUESTIONS
    kept = [OWN[1], QUESTIONS[0]]
    assert brief_agent.answer_earlier(bfx.data_root, "pa", {k: "keep" if t in kept else "remove" for t, k in ask.items()}, TODAY) == 2
    assert _waiting(bfx) == {}
    assert brief_agent.latest(bfx.data_root, "pa", TODAY) == {"drafted": None, "questions": [OWN[1], f"{QUESTIONS[0]} (drafted {day})"]}
    # Another day asks again about the kept ones, never the removed.
    assert list(_waiting(bfx, "2026-12-01")) == kept
    assert brief_agent.latest(bfx.data_root, "pa", "2026-12-01") == {"drafted": None, "questions": [], "waiting": 2}


def test_todays_questions_arent_asked_about_and_saving_them_keeps_the_older_ones_waiting(bfx):
    brief_agent.save_owner_questions(bfx.data_root, "pa", OWN, "2026-11-20")
    brief_agent.save_owner_questions(bfx.data_root, "pa", ["Typed today", OWN[0]], TODAY)  # one of them typed again
    assert brief_agent.latest(bfx.data_root, "pa", TODAY) == {"drafted": None, "questions": ["Typed today", OWN[0]], "waiting": 1}
    assert list(_waiting(bfx)) == [OWN[1]]


def test_setting_todays_draft_aside_never_turns_an_older_list_into_todays(bfx):
    brief_agent.save_owner_questions(bfx.data_root, "pa", OWN, "2026-11-20")
    brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", QUESTIONS, TODAY)
    brief_agent.set_draft_aside(bfx.data_root, "pa", brief_agent.for_page(bfx.data_root, "pa", TODAY)["draft"]["id"], TODAY)
    assert brief_agent.latest(bfx.data_root, "pa", TODAY) == {"drafted": None, "questions": [], "waiting": 2}


def test_an_answer_that_misses_one_or_is_out_of_date_or_too_many_changes_nothing(bfx):
    brief_agent.save_owner_questions(bfx.data_root, "pa", OWN, "2026-11-20")
    ask = _waiting(bfx)
    with pytest.raises(UserError, match="Keep or Remove for each"):
        brief_agent.answer_earlier(bfx.data_root, "pa", {ask[OWN[0]]: "keep"}, TODAY)
    with pytest.raises(UserError, match="changed since"):
        brief_agent.answer_earlier(bfx.data_root, "pa", dict.fromkeys([*ask.values(), "0" * 16], "keep"), TODAY)
    brief_agent.save_owner_questions(bfx.data_root, "pa", [f"Today {n}" for n in range(4)], TODAY)
    with pytest.raises(UserError, match="remove 1 more"):
        brief_agent.answer_earlier(bfx.data_root, "pa", dict.fromkeys(ask.values(), "keep"), TODAY)
    assert _waiting(bfx) == ask


def test_a_new_draft_the_same_day_leaves_the_kept_questions_on_the_brief(bfx):
    day, new = "2026-11-20", ["Is the zindle dose right?", "Should the scan be repeated?", "Is a specialist needed?"]
    brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", QUESTIONS, day)
    ask = _waiting(bfx)
    brief_agent.answer_earlier(bfx.data_root, "pa", {k: "keep" if t == QUESTIONS[0] else "remove" for t, k in ask.items()}, TODAY)
    brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", new, TODAY)
    printed = [f"{QUESTIONS[0]} (drafted {day})", *(f"{q} (drafted {TODAY})" for q in new)]
    assert brief_agent.latest(bfx.data_root, "pa", TODAY)["questions"] == printed
    assert _waiting(bfx) == {}
    assert list(_waiting(bfx, "2026-12-01")) == [QUESTIONS[0], *new]  # and all are asked about on a later day
    brief_agent.save_owner_questions(bfx.data_root, "pa", ["Typed today"], TODAY)
    assert brief_agent.latest(bfx.data_root, "pa", TODAY)["questions"] == ["Typed today", *printed]
    # A later answer about the old one doesn't touch a draft of that day.
    ask = _waiting(bfx, "2026-12-01")
    brief_agent.answer_earlier(bfx.data_root, "pa", {k: "keep" if t in (QUESTIONS[0], new[1]) else "remove" for t, k in ask.items()}, "2026-12-01")
    assert [q.split(" (")[0] for q in brief_agent.latest(bfx.data_root, "pa", "2026-12-01")["questions"]] == [QUESTIONS[0], new[1]]
    # Setting the list aside takes both off.
    brief_agent.set_draft_aside(bfx.data_root, "pa", brief_agent.for_page(bfx.data_root, "pa", "2026-12-01")["draft"]["id"], "2026-12-01")
    assert brief_agent.latest(bfx.data_root, "pa", "2026-12-01") is None


def test_removing_every_question_of_an_earlier_draft_ends_it(bfx):
    brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", QUESTIONS, "2026-11-20")
    brief_agent.answer_earlier(bfx.data_root, "pa", dict.fromkeys(_waiting(bfx).values(), "remove"), TODAY)
    assert brief_agent.latest(bfx.data_root, "pa", TODAY) is None and _waiting(bfx, "2026-12-01") == {}


def test_brief_render_says_how_many_earlier_questions_it_left_out(bfx, run, monkeypatch):
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    confirm_settings(bfx)
    brief_agent.save_owner_questions(bfx.data_root, "pa", OWN, "2026-11-20")
    path, n = brief.render(bfx.cfg, bfx.ctx.cache_db, "pa", TODAY)
    assert "2 question(s) from an earlier day were left out" in brief.summary("pa", n)
    assert not any(q in (path.parent / f).read_text(encoding="utf-8") for q in OWN for f in (brief.HTML, brief.INPUT))
