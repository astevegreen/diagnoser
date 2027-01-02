"""Grouped top navigation bar and persistent profile switcher (Phase 2 PR 1)."""

from __future__ import annotations

import re

from fastapi.testclient import TestClient

from diagnoser.fixtures import demo_fixtures, stage_review_demo, write_demo_brief, write_demo_history
from diagnoser.fixtures_tracking import write_demo_tracking
from diagnoser.inventory import scan, sha256_file, write as write_inventory
from diagnoser.rebuild import run_rebuild
from diagnoser.serve import home_page
from diagnoser.serve.app import create_app
from diagnoser.serve.nav import build_nav_context
from diagnoser.serve.page_base import CSP, PROFILE_COOKIE, SCRIPT_CSP, ServeState

PORT = 54331
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}


def _client(fx, mode: str = "fixtures"):
    state = ServeState(ctx=fx.ctx, port=PORT, mode=mode)
    c = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    if mode == "real":
        assert c.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return state, c


def test_grouped_nav_renders_on_all_primary_routes_with_strict_csp(fx):
    write_inventory(fx.cfg, scan(fx.cfg).inventory)
    stage_review_demo(fx)
    write_demo_history(fx)
    write_demo_tracking(fx)
    write_demo_brief(fx, "pa", "2026-11-30")
    run_rebuild(fx.ctx, fx.cfg)
    doc_id = sha256_file(fx.files["letterhead"])[:16]

    _, c = _client(fx)

    top_routes = [
        ("/", "Home"),
        ("/review", "Review"),
        ("/trends", "Trends"),
        ("/duplicates", "Duplicates"),
        ("/spot-check", "Spot-check"),
        ("/inventory", "Inventory"),
        ("/issues", "Issues"),
        ("/medications", "Medications"),
        ("/garmin", "Garmin"),
        ("/genome", "Genome"),
        ("/possibilities", "Possibilities"),
        ("/briefs", "Briefs"),
        ("/setup", "Setup"),
        ("/mappings", "LOINC map"),
        ("/ranges", "Set ranges"),
        ("/panels", "Panel names"),
        ("/safety", "Safety rules"),
        ("/sources", "Source map"),
        ("/phone", "Phone queue"),
        ("/sent", "What was sent"),
        ("/share-check", "Share check"),
    ]

    for path, active_label in top_routes:
        r = c.get(path)
        assert r.status_code == 200, path
        expected_csp = SCRIPT_CSP if path in ("/medications", "/issues", "/setup") else CSP
        assert r.headers["content-security-policy"] == expected_csp, path
        if path not in ("/medications", "/issues", "/setup"):
            assert "<script" not in r.text.lower(), path
        for group in ("Home", "Health"):
            assert f'<span class="nav-group-label">{group}</span>' in r.text, (path, group)
        assert '<header class="site-header">' in r.text, path
        assert '<div class="profile-bar" aria-label="Active profile">' in r.text, path
        assert 'data-profile-slot="0"' in r.text, path
        assert "← Diagnoser" not in r.text, path
        assert "Back to Diagnoser home" not in r.text, path
        # Exact active nav marker: the page's own link, or Records & setup for a page it lists. These records
        # hold no Genome report, so that link is hidden and nothing is marked there.
        marked = [(cur, label.strip()) for cur, label in re.findall(r'class="nav-active" aria-current="(page|true)">([^<]*)', r.text)]
        if path == "/genome":
            assert marked == [], (path, marked)
        elif path in ("/", "/trends", "/issues", "/medications", "/garmin", "/possibilities", "/briefs"):
            assert marked == [("page", active_label)], (path, marked)
        else:
            assert marked == [("true", "Records &amp; setup")], (path, marked)

    # Contextual sub-breadcrumbs are preserved on sub-pages
    r_rev = c.get(f"/review/pa/{doc_id}")
    assert r_rev.status_code == 200 and "← Review queue" in r_rev.text and "← Diagnoser" not in r_rev.text
    r_brief = c.get("/briefs/pa/2026-11-30")
    assert r_brief.status_code == 200 and "← Briefs" in r_brief.text
    r_ext = c.get("/setup/run/extract")
    assert r_ext.status_code == 200 and "Back to Home" in r_ext.text


def test_closed_screens_omit_nav_and_never_leak_profiles(fx, monkeypatch):
    state, c_real = _client(fx, mode="real")
    c_real.cookies.clear()
    r_403 = c_real.get("/")
    assert r_403.status_code == 403
    assert "site-header" not in r_403.text
    assert "Quillon" not in r_403.text
    assert r_403.headers["content-security-policy"] == CSP

    _, c_fx = _client(fx, mode="fixtures")
    r_quit = c_fx.post("/_quit", headers=POST)
    assert r_quit.status_code == 200 and "site-header" not in r_quit.text

    def boom(*_a, **_kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(home_page, "page_model", boom)
    r_500 = c_fx.get("/")
    assert r_500.status_code == 500 and "site-header" not in r_500.text


def test_closed_screens_follow_the_appearance_pick(fx, monkeypatch):
    from diagnoser.serve.page_base import THEME_COOKIE

    _, c_real = _client(fx, mode="real")
    c_real.cookies.clear()
    assert '<meta name="color-scheme" content="light dark">' in c_real.get("/").text  # no pick: Windows decides
    c_real.cookies.set(THEME_COOKIE, "dark")
    r_403 = c_real.get("/")
    assert r_403.status_code == 403 and '<meta name="color-scheme" content="dark">' in r_403.text

    _, c_fx = _client(fx, mode="fixtures")
    c_fx.cookies.set(THEME_COOKIE, "light")

    def boom(*_a, **_kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(home_page, "page_model", boom)
    r_500 = c_fx.get("/")
    assert r_500.status_code == 500 and '<meta name="color-scheme" content="light">' in r_500.text
    r_quit = c_fx.post("/_quit", headers=POST)
    assert r_quit.status_code == 200 and '<meta name="color-scheme" content="light">' in r_quit.text


def test_profile_switch_cookie_origin_and_open_redirect_protection(fx):
    write_demo_history(fx)
    run_rebuild(fx.ctx, fx.cfg)
    _, c = _client(fx, mode="real")

    # Missing or wrong Origin is refused with 403
    assert c.post("/profile/switch", data={"profile": "pb", "next": "/issues"}).status_code == 403
    assert c.post("/profile/switch", data={"profile": "pb", "next": "/issues"}, headers={"Origin": "http://evil.example"}).status_code == 403

    # Valid switch sets strict HttpOnly cookie and appends ?profile=pb on profile-scoped paths
    r = c.post("/profile/switch", data={"profile": "pb", "next": "/issues?profile=pa&extra=1"}, headers=POST)
    assert r.status_code == 303
    assert r.headers["location"] == "/issues?profile=pb"
    cookie = r.headers["set-cookie"].lower()
    assert PROFILE_COOKIE in cookie and "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie

    # Open-redirect targets are rejected cleanly
    for bad_next in (
        "//evil.example/foo",
        "https://evil.example/foo",
        "http://127.0.0.1:9999/issues",
        "/\\evil.example",
        "/\t\\evil.example",
        "/\x00/issues",
        "/\x7f/issues",
        "/issues\r\nX-Injected: 1",
        "javascript:alert(1)",
        "issues",
        "",
    ):
        r_bad = c.post("/profile/switch", data={"profile": "pb", "next": bad_next}, headers=POST)
        assert r_bad.status_code == 303 and r_bad.headers["location"] == "/", bad_next

    # Switching while viewing a person's review doc or brief redirects safely
    r_rev = c.post("/profile/switch", data={"profile": "pb", "next": "/review/pa/0123456789abcdef"}, headers=POST)
    assert r_rev.status_code == 303 and r_rev.headers["location"] == "/review"

    r_br = c.post("/profile/switch", data={"profile": "pb", "next": "/briefs/pa/2026-11-30"}, headers=POST)
    assert r_br.status_code == 303 and r_br.headers["location"] == "/briefs?profile=pb"

    # Invalid profile token does not set cookie and returns to /
    c.cookies.clear()
    _, c2 = _client(fx, mode="real")
    r_inv = c2.post("/profile/switch", data={"profile": "zz", "next": "/issues"}, headers=POST)
    assert r_inv.status_code == 303 and r_inv.headers["location"] == "/"
    assert PROFILE_COOKIE not in r_inv.headers.get("set-cookie", "")


def test_profile_persists_across_pages_and_changes_accent_slot(fx):
    write_demo_history(fx)
    write_demo_tracking(fx)
    run_rebuild(fx.ctx, fx.cfg)
    _, c = _client(fx)

    # Default is pa (slot 0)
    r0 = c.get("/")
    assert r0.status_code == 200
    assert 'data-profile-slot="0"' in r0.text
    assert 'href="/issues?profile=pa"' in r0.text

    # Switch to pb via POST /profile/switch
    r_sw = c.post("/profile/switch", data={"profile": "pb", "next": "/"}, headers=POST)
    assert r_sw.status_code == 303 and r_sw.headers["location"] == "/"

    # Subsequent pages without ?profile= remember pb and use slot 1
    for path in ("/", "/issues", "/medications", "/trends", "/duplicates", "/briefs", "/possibilities", "/garmin", "/phone"):
        r = c.get(path)
        assert r.status_code == 200, path
        assert 'data-profile-slot="1"' in r.text, path
        assert 'href="/trends?profile=pb"' in r.text, path
        assert 'name="profile" value="pb" class="profile-btn active"' in r.text, path

    # Explicit ?profile=pa overrides cookie and updates cookie back to pa
    r_pa = c.get("/issues?profile=pa")
    assert r_pa.status_code == 200
    assert 'data-profile-slot="0"' in r_pa.text
    assert f"{PROFILE_COOKIE}=pa" in r_pa.headers.get("set-cookie", "")

    # Next page without ?profile= now stays on pa
    r_med = c.get("/medications")
    assert r_med.status_code == 200 and 'data-profile-slot="0"' in r_med.text

    # Unknown ?profile=zz falls back cleanly and is never echoed in HTML
    r_zz = c.get("/trends?profile=zz")
    assert r_zz.status_code == 200 and "zz" not in r_zz.text
    assert PROFILE_COOKIE not in r_zz.headers.get("set-cookie", "")


def test_cache_route_falls_back_when_new_profile_not_yet_in_cache(fx):
    write_demo_history(fx)
    run_rebuild(fx.ctx, fx.cfg)
    # Add a third profile pc in profiles.toml without rebuilding cache
    profiles_path = fx.data_root / "private" / "profiles.toml"
    profiles_path.write_text(
        profiles_path.read_text(encoding="utf-8") + '\n[profiles.pc]\ndisplay_name = "Tegan Testperson"\n',
        encoding="utf-8",
    )
    _, c = _client(fx)
    assert c.post("/profile/switch", data={"profile": "pc", "next": "/trends"}, headers=POST).status_code == 303
    r = c.get("/trends")
    assert r.status_code == 200
    # Cache only has pa/pb so trends falls back to pa cleanly while still listing pc in the switcher
    assert 'data-profile-slot="0"' in r.text
    assert "Tegan Testperson" in r.text


def test_build_nav_context_handles_missing_and_malformed_config(fx):
    state = ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")
    # Malformed machine.toml -> no crash
    fx.ctx.machine_toml.write_text("not = [valid toml", encoding="utf-8")
    nav = build_nav_context(state, None)
    assert nav["active_profile"] is None and nav["profiles_meta"] == [] and len(nav["nav_groups"]) == 3

    # Missing machine.toml -> no crash
    fx.ctx.machine_toml.unlink()
    nav_missing = build_nav_context(state, None)
    assert nav_missing["active_profile"] is None and nav_missing["profiles_meta"] == []

    # Malformed profiles.toml -> no crash
    (fx.data_root / "private" / "profiles.toml").write_bytes(b"\xff\xfe[bad")
    nav2 = build_nav_context(state, None, cfg=fx.cfg)
    assert nav2["active_profile"] is None and nav2["profiles_meta"] == []


def test_fixtures_smoke_navigation_preserves_switched_profile(tmp_path):
    dfx = demo_fixtures(tmp_path)
    state = ServeState(ctx=dfx.ctx, port=PORT, mode="fixtures")
    c = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)

    assert c.get("/").status_code == 200
    r_sw = c.post("/profile/switch", data={"profile": "pb", "next": "/issues"}, headers=POST)
    assert r_sw.status_code == 303 and r_sw.headers["location"] == "/issues?profile=pb"
    for path in ("/issues", "/medications", "/trends", "/briefs", "/setup"):
        r = c.get(path)
        assert r.status_code == 200, path
        assert 'data-profile-slot="1"' in r.text, path


def test_post_only_routes_canonicalize_current_path_and_switch_targets(fx):
    write_demo_history(fx)
    run_rebuild(fx.ctx, fx.cfg)
    state, c = _client(fx)

    # 422 re-renders on POST-only routes emit GET-safe hidden next values (never POST-only URLs)
    r_iss_422 = c.post("/issues/pa", data={"action": "create", "title": ""}, headers=POST)
    assert r_iss_422.status_code == 422
    assert 'name="next" value="/issues?profile=pa"' in r_iss_422.text

    r_med_422 = c.post("/medications/pa", data={"action": "add", "name": "", "item_kind": "rx"}, headers=POST)
    assert r_med_422.status_code == 422
    assert 'name="next" value="/medications?profile=pa"' in r_med_422.text

    r_setup_422 = c.post("/setup/gemini-key", data={"gemini_key": ""}, headers=POST)
    assert r_setup_422.status_code == 422
    assert 'name="next" value="/setup"' in r_setup_422.text

    r_prof_422 = c.post("/setup/profiles", data={"profile": "pa", "genome_sample": "../bad"}, headers=POST)
    assert r_prof_422.status_code == 422
    assert 'name="next" value="/setup"' in r_prof_422.text

    # 409 lock busy on /setup/run/rebuild also emits /setup
    assert state.run_lock.acquire(blocking=False)
    try:
        r_setup_409 = c.post("/setup/run/rebuild", headers=POST)
        assert r_setup_409.status_code == 409
        assert 'name="next" value="/setup"' in r_setup_409.text
    finally:
        state.run_lock.release()

    # POST /profile/switch directly canonicalizes POST-only next targets to valid GET URLs
    cases = [
        ("/issues/pa", "/issues?profile=pb"),
        ("/medications/pa", "/medications?profile=pb"),
        ("/phone/pa", "/phone?profile=pb"),
        ("/trends/pa/follow-up", "/trends?profile=pb"),
        ("/duplicates/pa", "/duplicates?profile=pb"),
        ("/possibilities/pa", "/possibilities?profile=pb"),
        ("/spot-check/pa/0123456789abcdef", "/spot-check"),
        ("/ranges/accept", "/ranges"),
        ("/ranges/fasting", "/ranges"),
        ("/panels/accept", "/panels"),
        ("/safety/accept", "/safety"),
        ("/setup/identities", "/setup"),
        ("/setup/profiles", "/setup"),
        ("/setup/gemini-key", "/setup"),
        ("/setup/run/inventory", "/setup"),
        ("/setup/run/import", "/setup"),
        ("/setup/run/rebuild", "/setup"),
        ("/review/pa/0123456789abcdef/dismiss", "/review"),
    ]
    for post_path, expected_get in cases:
        r = c.post("/profile/switch", data={"profile": "pb", "next": post_path}, headers=POST)
        assert r.status_code == 303 and r.headers["location"] == expected_get, post_path
        r_get = c.get(r.headers["location"])
        assert r_get.status_code == 200, (post_path, r.headers["location"])


def test_appearance_pick_sets_the_page_colour_scheme_and_returns_to_the_page(fx):
    from diagnoser.serve.page_base import THEME_COOKIE

    _, c = _client(fx)
    r0 = c.get("/trends")
    assert '<meta name="color-scheme" content="light dark">' in r0.text  # Auto follows Windows
    assert 'action="/settings/theme"' in r0.text and 'value="system" aria-pressed="true"' in r0.text

    r = c.post("/settings/theme", data={"theme": "dark", "next": "/trends?profile=pb"}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == "/trends?profile=pb"
    cookie = r.headers["set-cookie"]
    assert f"{THEME_COOKIE}=dark" in cookie and "HttpOnly" in cookie and "SameSite=strict" in cookie
    page = c.get("/trends").text
    assert '<meta name="color-scheme" content="dark">' in page and 'value="dark" aria-pressed="true"' in page

    c.post("/settings/theme", data={"theme": "light", "next": "/"}, headers=POST)
    assert '<meta name="color-scheme" content="light">' in c.get("/").text

    # Auto clears the pick; anything unknown counts as Auto and is never echoed.
    r_auto = c.post("/settings/theme", data={"theme": "system", "next": "/setup"}, headers=POST)
    assert r_auto.headers["location"] == "/setup" and f'{THEME_COOKIE}=""' in r_auto.headers["set-cookie"]
    assert '<meta name="color-scheme" content="light dark">' in c.get("/").text
    c.cookies.set(THEME_COOKIE, "<script>")
    page = c.get("/").text
    assert '<meta name="color-scheme" content="light dark">' in page and "<script>" not in page


def test_appearance_pick_only_returns_to_this_page(fx):
    _, c = _client(fx)
    for bad_next in ("https://evil.example/", "//evil.example", "/\\evil", "javascript:alert(1)", "", "\n/x", "//[x"):
        r = c.post("/settings/theme", data={"theme": "dark", "next": bad_next}, headers=POST)
        assert r.status_code == 303 and r.headers["location"] == "/", bad_next
    # A profile in the return path is kept only when it is a real one; a POST-only path lands on its page.
    assert c.post("/settings/theme", data={"theme": "dark", "next": "/issues?profile=zz"}, headers=POST).headers["location"] == "/issues?profile=pa"
    assert c.post("/settings/theme", data={"theme": "dark", "next": "/review/pa/0123456789abcdef"}, headers=POST).headers["location"] == "/review"
    assert c.post("/settings/theme", data={"theme": "dark", "next": "/settings/theme"}, headers=POST).headers["location"] == "/"
    # Like every POST, a foreign Origin is refused.
    assert c.post("/settings/theme", data={"theme": "dark", "next": "/"}, headers={"Origin": "https://evil.example"}).status_code == 403


def test_nav_puts_health_first_and_the_upkeep_behind_one_link(fx):
    state = ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")
    nav = build_nav_context(state, None, cfg=fx.cfg)
    assert [g["label"] for g in nav["nav_groups"]] == ["Home", "Health", ""]
    assert [i["label"] for i in nav["nav_groups"][1]["items"]][:3] == ["Issues", "Medications", "Trends"]
    assert [i["label"] for i in nav["nav_groups"][2]["items"]] == ["Records & setup"]


def test_sources_and_mappings_link_to_each_other_and_inventory_shows_no_milestone_codes(fx):
    write_inventory(fx.cfg, scan(fx.cfg).inventory)
    _, c = _client(fx)
    sources = c.get("/sources").text
    mappings = c.get("/mappings").text
    assert 'href="/mappings">See also: LOINC map' in sources
    assert 'href="/sources">See also: Source map' in mappings
    assert 'href="/sources"' not in sources.split("<main", 1)[-1].split("</header>", 1)[0]
    assert 'href="/mappings"' not in mappings.split("<main", 1)[-1].split("</header>", 1)[0]
    inv = c.get("/inventory").text
    assert not re.search(r"\bM\d(\.\d)?\b", inv)
