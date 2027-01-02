"""Tests for the guided Setup page, live checklist, and plain-English forms."""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
import tomllib
import types

import pytest
from fastapi.testclient import TestClient

from conftest import drawn
from diagnoser.fixtures import stage_review_demo
from diagnoser.inventory import sha256_file
from diagnoser import (
    evidence, inventory, issues, keystore, medications, rebuild, review_files, review_queue, review_save, scrub,
    setup_checklist, setup_page, setup_people,
)
from diagnoser.errors import UserError
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import _enhance_integrity, SCRIPT_CSP, ServeState

PORT = 54322
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
FAKE_KEY = "AIzaSYNTHETICkey0123456789abcdef"


@pytest.fixture
def fake_keyring(monkeypatch):
    store: dict[tuple[str, str], str] = {}

    class FakeBackend:
        pass

    kr = types.SimpleNamespace(
        get_password=lambda s, a: store.get((s, a)),
        set_password=lambda s, a, v: store.__setitem__((s, a), v),
        get_keyring=lambda: FakeBackend(),
    )
    monkeypatch.setattr(keystore, "_keyring", lambda: kr)
    return store


def _make_client(fx, mode: str = "real"):
    state = ServeState(ctx=fx.ctx, port=PORT, mode=mode)
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    if mode == "real":
        r = client.get("/_auth", params={"t": state.new_token()})
        assert r.status_code == 302
    return state, client


def _list_hash(client, tok):
    page = client.get("/setup").text
    m = re.search(rf'name="profile" value="{tok}">\s*<input type="hidden" name="list_hash" value="([0-9a-f]{{16}})"', page)
    assert m, "the form carries the hash"
    return m.group(1)


def set_birth_dates(root, *tokens):
    """Give each profile a synthetic birth_date line after its header in profiles.toml."""
    path = root / "private" / "profiles.toml"
    text = path.read_text(encoding="utf-8")
    for tok in tokens:
        text = text.replace(f"[profiles.{tok}]\n", f"[profiles.{tok}]\nbirth_date = 1979-04-17\n", 1)
    path.write_text(text, encoding="utf-8")


def test_profile_step_is_not_done_while_a_birth_date_is_blank(fx, fake_keyring):
    root = fx.data_root
    state, client = _make_client(fx, mode="real")
    def by_id(s):
        return {step.id: step for step in s.steps}

    s0 = setup_checklist.build_checklist(state, fx.ctx.load())
    assert not by_id(s0)["profiles"].done
    assert "pa" in by_id(s0)["profiles"].status_text and "pb" in by_id(s0)["profiles"].status_text
    assert "hidden from AI tools" in by_id(s0)["profiles"].status_text

    set_birth_dates(root, "pa")
    s1 = setup_checklist.build_checklist(state, fx.ctx.load())
    assert not by_id(s1)["profiles"].done
    assert "pb" in by_id(s1)["profiles"].status_text and "pa" not in by_id(s1)["profiles"].status_text

    set_birth_dates(root, "pb")
    s2 = setup_checklist.build_checklist(state, fx.ctx.load())
    assert by_id(s2)["profiles"].done


def test_profile_badge_is_to_check_until_every_birth_date_is_set(fx, fake_keyring):
    root = fx.data_root
    # Profile settings is step 1 (before Privacy list); with missing birth dates it is the next step and warns clearly.
    (root / "private" / "identities.json").write_text(
        json.dumps({"version": 1, "profiles": {"pa": {"names": []}, "pb": {"names": []}}}), encoding="utf-8"
    )
    _, client = _make_client(fx, mode="real")
    page = client.get("/setup").text
    assert page.index('id="profiles"') < page.index('id="identities"')
    def scoped(html):
        return html.split('id="profiles"', 1)[1].split("</summary>", 1)[0]
    assert "Next step" in scoped(page)
    set_birth_dates(root, "pa", "pb")
    assert "Next step" not in scoped(client.get("/setup").text)


def test_setup_opens_add_first_person_when_no_profiles_exist(fx, fake_keyring):
    (fx.data_root / "private" / "profiles.toml").write_text("[profiles]\n", encoding="utf-8")
    _, client = _make_client(fx, mode="real")
    page = client.get("/setup").text
    assert "Add the first person" in page
    assert 'id="add-person" class="setup-disclosure add-person" open' in page
    assert "PDFs and scanned images sent to Google's Gemini reader go as they are" in page
    assert "a PDF of your own notes or a saved AI chat" in page
    assert "Start with yourself" in page and "Add someone else in the household" not in page


def test_setup_page_renders_and_home_banner_shows_progress(fx, fake_keyring):
    # Complete step 1 (birth dates) and clear identities so step 2 is next.
    set_birth_dates(fx.data_root, "pa", "pb")
    id_path = fx.data_root / "private" / "identities.json"
    id_path.write_text(json.dumps({"version": 1, "profiles": {"pa": {"names": []}, "pb": {"names": []}}}), encoding="utf-8")

    _, client = _make_client(fx, mode="real")

    home = client.get("/")
    assert home.status_code == 200
    assert "Setup progress:" in home.text
    assert 'href="/setup"' in home.text
    assert "Fill in your privacy list" in home.text

    page = client.get("/setup")
    assert page.status_code == 200
    assert "Setup checklist" in page.text
    assert "Next step" in page.text
    assert page.headers["content-security-policy"] == SCRIPT_CSP
    assert f'src="/static/enhance.js" integrity="{_enhance_integrity()}"' in page.text
    assert 'type="password"' in page.text
    assert 'autocomplete="off"' in page.text


def test_checklist_progression_from_incomplete_to_complete(fx, fake_keyring):
    root = fx.data_root
    # Start with a clean, incomplete state on every step:
    # 1. Empty identities
    (root / "private" / "identities.json").write_text(
        json.dumps({"version": 1, "profiles": {"pa": {"names": []}, "pb": {"names": []}}}),
        encoding="utf-8",
    )
    # Every profile has a birth date, so the profile step can be done.
    set_birth_dates(root, "pa", "pb")
    # 2. Empty inventory
    (root / "private" / "inventory.json").write_text(
        json.dumps({"version": 2, "documents": {}}),
        encoding="utf-8",
    )
    # 3. Clear verified & staging & events & cache
    for folder in ("verified", "staging", "events"):
        target = root / folder
        if target.is_dir():
            for p in target.rglob("*"):
                if p.is_file():
                    p.unlink()
    if fx.ctx.cache_db.exists():
        fx.ctx.cache_db.unlink()

    state, client = _make_client(fx, mode="real")
    s0 = setup_checklist.build_checklist(state, fx.ctx.load())
    def by_id(s):
        return {step.id: step for step in s.steps}

    assert not by_id(s0)["identities"].done
    assert s0.next_step is not None and s0.next_step.id == "identities"
    assert by_id(s0)["profiles"].done  # display names, 1 garmin and a birth date each
    assert not by_id(s0)["gemini_key"].done
    assert not by_id(s0)["agent_settings"].done
    assert not by_id(s0)["inventory"].done
    assert not by_id(s0)["extract_review"].done
    assert not by_id(s0)["import_rebuild"].done
    assert not by_id(s0)["meds_issues"].done

    # Complete step 1: identities for both profiles
    for tok, name in (("pa", "Synth Alpha"), ("pb", "Synth Beta")):
        r = client.post("/setup/identities", data={"profile": tok, "names": name, "list_hash": _list_hash(client, tok)}, headers=POST)
        assert r.status_code == 303
    s1 = setup_checklist.build_checklist(state, fx.ctx.load())
    assert by_id(s1)["identities"].done
    assert s1.next_step is not None and s1.next_step.id == "gemini_key"

    # Complete step 3: Gemini key
    r = client.post("/setup/gemini-key", data={"gemini_key": FAKE_KEY}, headers=POST)
    assert r.status_code == 303
    s2 = setup_checklist.build_checklist(state, fx.ctx.load())
    assert by_id(s2)["gemini_key"].done
    assert s2.next_step is not None and s2.next_step.id == "agent_settings"

    # Complete step 4: agent privacy settings
    r = client.post(
        "/settings/agent-data",
        data={"claude_training_off": "on", "antigravity_telemetry_off": "on"},
        headers=POST,
    )
    assert r.status_code == 303
    s3 = setup_checklist.build_checklist(state, fx.ctx.load())
    assert by_id(s3)["agent_settings"].done
    assert s3.next_step is not None and s3.next_step.id == "inventory"

    # Complete step 5: scan inventory and assign any mixed-root files
    cfg = fx.ctx.load()
    rep = inventory.scan(cfg)
    inventory.write(cfg, rep.inventory)
    inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
    owners = inventory.root_owners(root)
    pending = inventory.needs_profile(inv, owners)
    if pending:
        inventory.assign_profiles(root, {e.doc_id: "pa" for e in pending})
    s4 = setup_checklist.build_checklist(state, cfg)
    assert by_id(s4)["inventory"].done

    # Complete step 7: verified document with no staged queue
    vdir = root / "verified" / "pa"
    vdir.mkdir(parents=True, exist_ok=True)
    (vdir / "1111111111111111.json").write_text(
        json.dumps({
            "doc_id": "1111111111111111",
            "source_kind": "digital",
            "doc_type": "lab_report",
            "doc_date": "2026-01-10",
            "pages": 1,
            "revision": 1,
            "machine": "desktop",
            "verified_at": "2026-01-10T00:00:00Z",
        }),
        encoding="utf-8",
    )
    assert not review_queue.queue(root)
    s5 = setup_checklist.build_checklist(state, cfg)
    assert by_id(s5)["extract_review"].done

    # Records waiting for review don't hold Setup on step 7: the next step moves on, and Review is the first button
    first, second = vdir / "1111111111111111.json", vdir / "2222222222222222.json"
    second.write_text(first.read_text(encoding="utf-8").replace("1111111111111111", "2222222222222222"), encoding="utf-8")
    review_save.reopen(root, "pa", "2222222222222222", cfg.machine_id)
    waiting = setup_checklist.build_checklist(state, cfg)
    step = by_id(waiting)["extract_review"]
    assert not step.done and [b.label for b in step.buttons] == ["Review records", "Read new papers"]
    assert waiting.next_step is not None and waiting.next_step.id == "import_rebuild"
    assert waiting.next_step.buttons[0].label == "Update database"
    drop = root / "inbox" / "waiting.zip"
    drop.parent.mkdir(parents=True, exist_ok=True)
    drop.write_bytes(b"synthetic")
    assert setup_checklist.build_checklist(state, cfg).next_step.buttons[0].label == "Import inbox & Garmin"
    drop.unlink()
    page = client.get("/setup").text
    assert "/setup/run/rebuild" in page[page.index('id="update-database"'):page.index('class="setup-steps-details"')]
    # With nothing verified yet, reviewing one record does come first
    held = first.read_text(encoding="utf-8")
    first.unlink()
    none_verified = setup_checklist.build_checklist(state, cfg).next_step
    assert none_verified.id == "extract_review" and "Verify at least one, or dismiss them all" in none_verified.status_text
    # Every record dismissed, none verified: that review is finished too
    staged = review_files.staging_path(root, "pa", "2222222222222222")
    staged_text = staged.read_text(encoding="utf-8")
    second_text = second.read_text(encoding="utf-8")
    second.unlink()
    staged.write_text(json.dumps({**json.loads(staged_text), "status": "skipped"}), encoding="utf-8")
    aside = by_id(setup_checklist.build_checklist(state, cfg))["extract_review"]
    assert aside.done and "1 dismissed" in aside.status_text
    staged.write_text(staged_text, encoding="utf-8")
    second.write_text(second_text, encoding="utf-8")
    first.write_text(held, encoding="utf-8")
    # Once the other steps are done, the waiting records are the next step again
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(setup_checklist, "_mappings_step", lambda *a: (True, False, ""))
        rebuild.run_rebuild(fx.ctx, cfg)
        medications.act(root, "pa", {"action": "confirm", "items": []}, cfg.machine_id, cache_db=fx.ctx.cache_db)
        issues.act(root, "pa", {"action": "create", "title": "Elbow ache"}, cfg.machine_id)
        rebuild.run_rebuild(fx.ctx, cfg)
        assert setup_checklist.build_checklist(state, cfg).next_step.id == "extract_review"
    review_files.staging_path(root, "pa", "2222222222222222").unlink()

    # Complete step 8: rebuild cache (with empty inbox)
    rebuild.run_rebuild(fx.ctx, cfg)
    s6 = setup_checklist.build_checklist(state, cfg)
    assert by_id(s6)["import_rebuild"].done

    # A new event the cache lacks makes the step "to do" again, until the next rebuild
    issues.act(root, "pa", {"action": "create", "title": "Stale check"}, cfg.machine_id)
    stale = by_id(setup_checklist.build_checklist(state, cfg))["import_rebuild"]
    assert not stale.done and "behind" in stale.status_text
    rebuild.run_rebuild(fx.ctx, cfg)
    assert by_id(setup_checklist.build_checklist(state, cfg))["import_rebuild"].done

    # So does a birth date or sex changed after the rebuild
    from dx_scenario import change_person

    toml = root / "private" / "profiles.toml"
    before = toml.read_text(encoding="utf-8")
    change_person(fx, "birth_year", "1950")
    stale = by_id(setup_checklist.build_checklist(state, cfg))["import_rebuild"]
    assert not stale.done and "behind" in stale.status_text
    toml.write_text(before, encoding="utf-8")
    assert by_id(setup_checklist.build_checklist(state, cfg))["import_rebuild"].done

    # A check that itself fails stays "to do", with its own wording
    def boom(*a, **k):
        raise RuntimeError("synthetic")

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(evidence, "check_current", boom)
        broken = by_id(setup_checklist.build_checklist(state, cfg))["import_rebuild"]
    assert not broken.done and "couldn't be checked" in broken.status_text and "behind" not in broken.status_text

    # Complete step 9: confirm medications + add an issue
    medications.act(root, "pa", {"action": "confirm", "items": []}, cfg.machine_id, cache_db=fx.ctx.cache_db)
    issues.act(root, "pa", {"action": "create", "title": "Knee ache"}, cfg.machine_id)
    rebuild.run_rebuild(fx.ctx, cfg)
    s7 = setup_checklist.build_checklist(state, cfg)
    assert by_id(s7)["meds_issues"].done
    assert not s7.incomplete
    assert s7.done_count == s7.total_count


def test_save_identities_cleans_dedups_roundtrips_and_preserves_other_profiles(fx, fake_keyring):
    _, client = _make_client(fx, mode="real")
    id_path = fx.data_root / "private" / "identities.json"
    before = scrub.load_identities(id_path)
    pb_before = before["profiles"]["pb"]

    r = client.post(
        "/setup/identities",
        data={
            "profile": "pa",
            "list_hash": _list_hash(client, "pa"),
            "names": "  Synth One  \n\nSynth Two\nSynth One\n   ",
            "identifiers": "MRN-111\n\nMRN-222\nMRN-111",
            "phones": "555-0100\n",
            "addresses": "100 Oak Way\n\n100 Oak Way",
            "emails": "one@example.com\ntwo@example.com",
        },
        headers=POST,
    )
    assert r.status_code == 303
    assert "msg=identities_saved" in r.headers["location"]

    after = scrub.load_identities(id_path)
    assert after["profiles"]["pa"]["names"] == ["Synth One", "Synth Two"]
    assert after["profiles"]["pa"]["identifiers"] == ["MRN-111", "MRN-222"]
    assert after["profiles"]["pa"]["phones"] == ["555-0100"]
    assert after["profiles"]["pa"]["addresses"] == ["100 Oak Way"]
    assert after["profiles"]["pa"]["emails"] == ["one@example.com", "two@example.com"]
    # Other profile is untouched
    assert after["profiles"]["pb"] == pb_before


def test_stale_setup_tab_cannot_drop_a_name_masked_from_review(fx, fake_keyring):
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    stage_review_demo(fx)
    doc = sha256_file(fx.files["letterhead"])[:16]
    term = "Xyzzymask99"
    spath = review_files.staging_path(fx.data_root, "pa", doc)
    st = json.loads(spath.read_text(encoding="utf-8"))
    st["record"]["notes"] = [{"page": 1, "section": "Note", "text": f"Ref {term}"}]
    spath.write_text(json.dumps(st, indent=2), encoding="utf-8")

    _, client = _make_client(fx, mode="real")
    id_path = fx.data_root / "private" / "identities.json"
    stale = _list_hash(client, "pa")  # the Setup tab, rendered before the mask

    r = client.post(f"/review/pa/{doc}/mask", data={"term": term, "field": "names"} | drawn(fx.data_root, doc), headers=POST)
    assert r.status_code == 303
    assert term in scrub.load_identities(id_path)["profiles"]["pa"]["names"]
    before = id_path.read_bytes()

    r = client.post("/setup/identities", data={"profile": "pa", "names": "Synth One", "list_hash": stale}, headers=POST)
    assert r.status_code == 422
    assert "Nothing was saved" in r.text
    assert term in _identity_areas(r.text, "pa")["names"].splitlines()  # the saved list, as it is now
    assert id_path.read_bytes() == before
    assert term in scrub.load_identities(id_path)["profiles"]["pa"]["names"]

    # No hash at all fails closed too.
    r = client.post("/setup/identities", data={"profile": "pa", "names": "Synth One"}, headers=POST)
    assert r.status_code == 422
    assert id_path.read_bytes() == before

    # A reloaded form saves, sent whole as the browser sends it.
    form = _identity_areas(client.get("/setup").text, "pa") | {"names": f"Synth One\n{term}"}
    r = client.post("/setup/identities", data=form | {"profile": "pa", "list_hash": _list_hash(client, "pa")}, headers=POST)
    assert r.status_code == 303


def test_privacy_fields_turn_off_spellcheck_and_suggestions_but_notes_keep_it(fx, fake_keyring):
    _, client = _make_client(fx, mode="real")
    page = client.get("/setup").text
    ident = page.split('action="/setup/identities"', 1)[1].split("</form>", 1)[0]
    areas = re.findall(r"<textarea[^>]*>", ident)
    assert len(areas) >= 5
    for tag in areas:
        assert 'spellcheck="false"' in tag and 'writingsuggestions="false"' in tag
    # The path fields can hold a home path with a user name, so the browser's checker stays off there too.
    for tag in (re.search(r'<textarea id="custom-excludes"[^>]*>', page).group(0),
                re.search(r'<input [^>]*name="backup_dest"[^>]*>', page).group(0)):
        assert 'spellcheck="false"' in tag and 'writingsuggestions="false"' in tag
    # Review's free-text note textareas are untouched too.
    rv = (Path(setup_page.__file__).parent / "serve" / "templates" / "review.html").read_text(encoding="utf-8")
    assert 'name="{{ name }}" rows="3"' in rv and "writingsuggestions" not in re.search(r'<textarea name="\{\{ name \}\}"[^>]*>', rv).group(0)


def test_save_profiles_validates_birth_date_garmin_uniqueness_and_preserves_keys(fx, fake_keyring):
    _, client = _make_client(fx, mode="real")
    prof_path = fx.data_root / "private" / "profiles.toml"
    before = tomllib.loads(prof_path.read_text(encoding="utf-8"))
    pa_roots_before = before["profiles"]["pa"]["raw_roots"]
    pa_emails_before = before["profiles"]["pa"].get("emails")

    # Invalid birth_date rejected (422)
    r_bad_date = client.post(
        "/setup/profiles",
        data={"profile": "pa", "display_name": "Synth Owner", "birth_date": "1980-02-30", "garmin": "on"},
        headers=POST,
    )
    assert r_bad_date.status_code == 422
    assert "real calendar date" in r_bad_date.text

    # Invalid birth_date format rejected (422)
    r_bad_fmt = client.post(
        "/setup/profiles",
        data={"profile": "pa", "display_name": "Synth Owner", "birth_date": "05/14/1980", "garmin": "on"},
        headers=POST,
    )
    assert r_bad_fmt.status_code == 422

    # Two profiles with garmin = true rejected (pa already has garmin = true in fixtures)
    r_two_garmin = client.post(
        "/setup/profiles",
        data={"profile": "pb", "display_name": "Synth Spouse", "garmin": "on"},
        headers=POST,
    )
    assert r_two_garmin.status_code == 422
    assert "Only one profile can own Garmin exports" in r_two_garmin.text

    # Valid save updates display_name, birth_date, genome_sample, garmin and preserves raw_roots/emails
    r_ok = client.post(
        "/setup/profiles",
        data={
            "profile": "pa",
            "display_name": "Synth Updated",
            "birth_date": "1981-04-12",
            "genome_sample": "sample_pa",
            "garmin": "on",
        },
        headers=POST,
    )
    assert r_ok.status_code == 303
    after = tomllib.loads(prof_path.read_text(encoding="utf-8"))
    pa = after["profiles"]["pa"]
    assert pa["display_name"] == "Synth Updated"
    assert pa["birth_date"].isoformat() == "1981-04-12"
    assert pa["genome_sample"] == "sample_pa"
    assert pa["garmin"] is True
    assert pa["raw_roots"] == pa_roots_before
    assert pa.get("emails") == pa_emails_before

    # Unchecking garmin on pa then allows checking garmin on pb
    r_uncheck = client.post(
        "/setup/profiles",
        data={"profile": "pa", "display_name": "Synth Updated", "birth_date": ""},
        headers=POST,
    )
    assert r_uncheck.status_code == 303
    after2 = tomllib.loads(prof_path.read_text(encoding="utf-8"))
    assert "garmin" not in after2["profiles"]["pa"]
    assert "birth_date" not in after2["profiles"]["pa"]

    r_pb_garmin = client.post(
        "/setup/profiles",
        data={"profile": "pb", "display_name": "Synth Spouse", "garmin": "on"},
        headers=POST,
    )
    assert r_pb_garmin.status_code == 303
    after3 = tomllib.loads(prof_path.read_text(encoding="utf-8"))
    assert after3["profiles"]["pb"]["garmin"] is True


def test_gemini_key_form_real_mode_stores_valid_rejects_bad_never_echoes(fx, fake_keyring):
    _, client = _make_client(fx, mode="real")

    # Bad key (too short) rejected and never echoed
    bad_key = "short_key_123"
    r_bad = client.post("/setup/gemini-key", data={"gemini_key": bad_key}, headers=POST)
    assert r_bad.status_code == 422
    assert bad_key not in r_bad.text
    assert not fake_keyring

    # Bad key (contains whitespace) rejected and never echoed
    ws_key = "AIzaSYNTHETIC key 0123456789"
    r_ws = client.post("/setup/gemini-key", data={"gemini_key": ws_key}, headers=POST)
    assert r_ws.status_code == 422
    assert ws_key not in r_ws.text
    assert not fake_keyring

    # Valid key stored via keyring and never echoed in redirect or subsequent GET
    r_ok = client.post("/setup/gemini-key", data={"gemini_key": FAKE_KEY}, headers=POST)
    assert r_ok.status_code == 303
    assert FAKE_KEY not in r_ok.headers["location"]
    assert fake_keyring[(keystore.SERVICE, keystore.ACCOUNT)] == FAKE_KEY

    after = client.get("/setup?msg=gemini_key_saved")
    assert after.status_code == 200
    assert FAKE_KEY not in after.text
    assert "saved in Windows Credential Manager" in after.text


def test_gemini_key_form_fixtures_mode_does_not_touch_real_keyring(fx, monkeypatch):
    def explode(*args, **kwargs):
        raise AssertionError("fixtures mode must never touch keyring")

    kr = types.SimpleNamespace(get_password=explode, set_password=explode, get_keyring=explode)
    monkeypatch.setattr(keystore, "_keyring", lambda: kr)

    state, client = _make_client(fx, mode="fixtures")
    assert client.get("/setup").status_code == 200

    # Bad key still rejected without touching keyring
    r_bad = client.post("/setup/gemini-key", data={"gemini_key": "tiny"}, headers=POST)
    assert r_bad.status_code == 422
    assert not state.demo_gemini_key_set

    # Valid key stored only in ServeState memory for the demo session
    r_ok = client.post("/setup/gemini-key", data={"gemini_key": FAKE_KEY}, headers=POST)
    assert r_ok.status_code == 303
    assert "msg=gemini_key_demo" in r_ok.headers["location"]
    assert state.demo_gemini_key_set is True
    assert FAKE_KEY not in client.get("/setup").text


def test_setup_post_routes_refuse_missing_or_wrong_origin(fx, fake_keyring):
    _, client = _make_client(fx, mode="real")
    routes = [
        ("/setup/identities", {"profile": "pa", "names": "Synth"}),
        ("/setup/profiles", {"profile": "pa", "display_name": "Synth"}),
        ("/setup/gemini-key", {"gemini_key": FAKE_KEY}),
    ]
    for path, data in routes:
        assert client.post(path, data=data).status_code == 403
        assert client.post(path, data=data, headers={"Origin": "null"}).status_code == 403
        assert client.post(path, data=data, headers={"Origin": "http://evil.example"}).status_code == 403


def test_store_gemini_key_helper_validates_and_stores(fake_keyring):
    with pytest.raises(UserError):
        keystore.store_gemini_key("too_short")
    with pytest.raises(UserError):
        keystore.store_gemini_key("has spaces and is definitely long enough")
    msg = keystore.store_gemini_key(FAKE_KEY)
    assert fake_keyring[(keystore.SERVICE, keystore.ACCOUNT)] == FAKE_KEY
    assert FAKE_KEY not in msg


def test_checklist_optional_key_for_csv_only_and_unmatched_csv_step(fx, fake_keyring):
    root = fx.data_root
    # Tabular-only inventory (no PDF/image/text files)
    (root / "private" / "inventory.json").write_text(
        json.dumps({
            "version": 2,
            "documents": {
                "aaaaaaaaaaaaaaaa": {
                    "root": "pa1",
                    "path": "labs.csv",
                    "sha256": "a" * 64,
                    "kind": "tabular",
                    "format": "csv",
                    "lines": 10,
                }
            },
        }),
        encoding="utf-8",
    )
    # Drop an unmatched CSV in inbox/
    (root / "inbox" / "unmatched.csv").write_text("Test,Result,Date\nTSH,2.1,2026-01-01\n", encoding="utf-8")

    state, _ = _make_client(fx, mode="real")
    s = setup_checklist.build_checklist(state, fx.ctx.load())
    by_id = {step.id: step for step in s.steps}

    assert by_id["gemini_key"].done is True
    assert by_id["gemini_key"].optional is True
    assert "Optional" in by_id["gemini_key"].status_text

    assert by_id["sources"].done is False
    assert "spreadsheet" in by_id["sources"].status_text.lower()


def test_save_profile_handles_eof_without_trailing_newline(fx, fake_keyring):
    prof_path = fx.data_root / "private" / "profiles.toml"
    prof_path.write_text(prof_path.read_text(encoding="utf-8").rstrip("\r\n"), encoding="utf-8")

    _, client = _make_client(fx, mode="real")
    r = client.post(
        "/setup/profiles",
        data={"profile": "pb", "display_name": "Synth Spouse Updated", "birth_date": "1982-09-03"},
        headers=POST,
    )
    assert r.status_code == 303
    after = tomllib.loads(prof_path.read_text(encoding="utf-8"))
    assert after["profiles"]["pb"]["display_name"] == "Synth Spouse Updated"
    assert after["profiles"]["pb"]["birth_date"].isoformat() == "1982-09-03"


def _identity_areas(page: str, tok: str) -> dict[str, str]:
    """One profile's editable privacy-list boxes on the page: field name to the text in it."""
    (form,) = [f for f in re.findall(r'<form[^>]*action="/setup/identities".*?</form>', page, re.S) if f'name="profile" value="{tok}"' in f]
    return {name: html.unescape(text) for name, text in re.findall(r'<textarea[^>]* name="(\w+)"[^>]*>(.*?)</textarea>', form, re.S)}


def test_privacy_list_form_shows_the_saved_entries(fx, fake_keyring):
    """A box that comes up empty would wipe the saved entries on the next save."""
    _, client = _make_client(fx, mode="real")
    saved = scrub.load_identities(fx.data_root / "private" / "identities.json")["profiles"]["pa"]
    areas = _identity_areas(client.get("/setup").text, "pa")
    assert saved["names"]
    for field in scrub.FIELDS:
        assert areas[field].splitlines() == saved.get(field, [])


def test_refused_privacy_list_save_keeps_the_typed_text_beside_the_saved_list(fx, fake_keyring):
    state, client = _make_client(fx, mode="real")
    id_path = fx.data_root / "private" / "identities.json"
    before = id_path.read_bytes()
    saved = scrub.load_identities(id_path)["profiles"]["pa"]["names"]
    typed = "Synth Typed Name\nSecond </textarea> line"

    r = client.post("/setup/identities", data={"profile": "pa", "names": typed, "list_hash": "0"}, headers=POST)

    assert r.status_code == 422 and id_path.read_bytes() == before
    assert _identity_areas(r.text, "pa")["names"].splitlines() == saved
    box = re.search(r'<textarea id="typed-pa-names"([^>]*)>(.*?)</textarea>', r.text, re.S)
    assert box and html.unescape(box[2]).splitlines() == typed.splitlines()
    assert "readonly" in box[1] and "name=" not in box[1] and 'spellcheck="false"' in box[1]
    assert 'id="typed-pb-names"' not in r.text  # only the form that was sent
    assert 'id="typed-pa-emails"' not in r.text  # a field sent empty with nothing saved has nothing to show
    assert "Synth Typed Name" not in client.get("/setup").text  # kept in that answer only


def test_privacy_list_save_says_how_many_entries_it_removed(fx, fake_keyring):
    _, client = _make_client(fx, mode="real")
    id_path = fx.data_root / "private" / "identities.json"
    saved = scrub.load_identities(id_path)["profiles"]["pa"]
    form = {f: "\n".join(saved.get(f, [])) for f in scrub.FIELDS} | {"profile": "pa", "names": "Synth Replacement",
                                                                    "list_hash": _list_hash(client, "pa")}
    r = client.post("/setup/identities", data=form, headers=POST)
    assert r.status_code == 303
    assert r.headers["location"] == "/setup?msg=identities_saved#identities"
    page = client.get(r.headers["location"]).text
    assert f"{len(saved['names'])} entries removed." in page

    # A save that removes nothing says only that it saved.
    r = client.post("/setup/identities", data=form | {"list_hash": _list_hash(client, "pa")}, headers=POST)
    page = client.get(r.headers["location"]).text
    assert "Privacy list saved." in page and "removed." not in page


def test_privacy_list_save_asks_before_emptying_a_saved_field(fx, fake_keyring):
    _, client = _make_client(fx, mode="real")
    id_path = fx.data_root / "private" / "identities.json"
    before = id_path.read_bytes()
    saved = scrub.load_identities(id_path)["profiles"]["pa"]
    stale = _list_hash(client, "pa")
    form = {f: "\n".join(saved.get(f, [])) for f in scrub.FIELDS} | {"profile": "pa", "names": "Synth Typed", "emails": "",
                                                                    "list_hash": stale}

    r = client.post("/setup/identities", data=form, headers=POST)
    assert r.status_code == 422 and id_path.read_bytes() == before
    areas = _identity_areas(r.text, "pa")
    assert areas["names"] == "Synth Typed" and areas["emails"] == ""
    assert f'name="list_hash" value="{stale}"' in r.text
    assert 'name="confirm_empty" value="emails"' in r.text
    label = {key: text for key, text, _ in setup_people.IDENTITY_FIELD_META}["emails"]
    assert f"{label} (1 saved entry)" in r.text

    # A confirmation that doesn't cover every emptied field asks again.
    r = client.post("/setup/identities", data=form | {"phones": "", "confirm_empty": "emails"}, headers=POST)
    assert r.status_code == 422 and id_path.read_bytes() == before
    asked = re.search(r'name="confirm_empty" value="([^"]*)"', r.text)[1]
    assert set(asked.split()) == {"phones", "emails"}

    r = client.post("/setup/identities", data=form | {"confirm_empty": "emails"}, headers=POST)
    assert r.status_code == 303
    after = scrub.load_identities(id_path)["profiles"]["pa"]
    assert after["emails"] == [] and after["names"] == ["Synth Typed"]

    # The list changed since: a confirmation is refused like any stale save.
    r = client.post("/setup/identities", data=form | {"confirm_empty": "emails"}, headers=POST)
    assert r.status_code == 422 and "changed since you opened this page" in r.text
