"""Plain-English forms, progressive-enhancement JS/CSP, sliders, chips, and sectioned medications (R2)."""

from __future__ import annotations

import base64
import hashlib
import re
from html import unescape
from pathlib import Path

import pytest
from conftest import confirm_settings
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient

from diagnoser import events, issues, medications, rebuild, regimen
from diagnoser.fixtures import stage_review_demo
from diagnoser.inventory import scan, sha256_file, write as write_inventory
from diagnoser.serve import app as app_module
from diagnoser.serve.app import CSP, SCRIPT_CSP, ServeState, _enhance_integrity, create_app

PORT = 8781
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}

REPO = Path(__file__).resolve().parents[1]
APP_CSS = REPO / "src" / "diagnoser" / "serve" / "static" / "app.css"
ENHANCE_JS = REPO / "src" / "diagnoser" / "serve" / "static" / "enhance.js"


def _client(fx, mode: str = "fixtures"):
    state = ServeState(ctx=fx.ctx, port=PORT, mode=mode)
    return state, TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)


def _assert_unique_ids_and_refs(html: str) -> None:
    ids = re.findall(r'\bid="([^"]+)"', html)
    assert len(ids) == len(set(ids)), f"Duplicate HTML IDs: {[x for x in ids if ids.count(x) > 1]}"
    id_set = set(ids)
    for target in re.findall(r'\bfor="([^"]+)"', html):
        assert target in id_set, f"Missing label target id={target!r}"
    for refs in re.findall(r'\baria-describedby="([^"]+)"', html):
        for ref in refs.split():
            assert ref in id_set, f"Missing aria-describedby target id={ref!r}"


def _assert_only_enhance_script(html: str) -> None:
    scripts = re.findall(r"<script\b([^>]*)>(.*?)</script>", html, re.I | re.S)
    assert len(scripts) == 1, scripts
    attrs, body = scripts[0]
    assert body.strip() == ""
    assert 'src="/static/enhance.js"' in attrs
    assert f'integrity="{_enhance_integrity()}"' in attrs
    assert "defer" in attrs
    assert not re.search(r"\bon[a-z]+\s*=", html, re.I), "Inline event handler attribute found"


# ---- enhance.js, SRI, and scoped CSP ---------------------------------------------------


def test_enhance_js_is_served_auth_gated_and_strict(fx):
    state, real_client = _client(fx, mode="real")
    assert real_client.get("/static/enhance.js").status_code == 403

    auth = real_client.get("/_auth", params={"t": state.new_token()})
    assert auth.status_code == 302
    r = real_client.get("/static/enhance.js")
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/javascript")
    assert r.headers["cache-control"] == "no-store"
    expected_bytes = ENHANCE_JS.read_bytes()
    assert r.content == expected_bytes

    expected_sri = "sha256-" + base64.b64encode(hashlib.sha256(expected_bytes).digest()).decode("ascii")
    assert _enhance_integrity() == expected_sri

    js_text = expected_bytes.decode("utf-8")
    assert '"use strict"' in js_text
    assert "addEventListener" in js_text
    for forbidden in ("innerHTML", "eval(", "Function(", "document.write"):
        assert forbidden not in js_text


def test_script_csp_is_scoped_only_to_medications_and_issues_200_and_422(fx):
    write_inventory(fx.cfg, scan(fx.cfg).inventory)
    stage_review_demo(fx)
    doc_id = sha256_file(fx.files["letterhead"])[:16]
    _, c = _client(fx)

    # /medications, /issues, /setup, and /setup/run/extract GET 200 use SCRIPT_CSP + external enhance.js
    for path in ("/medications", "/issues", "/setup", "/setup/run/extract"):
        r = c.get(path)
        assert r.status_code == 200
        assert r.headers["content-security-policy"] == SCRIPT_CSP
        _assert_only_enhance_script(r.text)

    # 422 re-renders on /medications/{profile} and /issues/{profile} keep SCRIPT_CSP + enhance.js
    r_med_422 = c.post("/medications/pa", data={"action": "add", "name": "", "item_kind": "rx"}, headers=POST)
    assert r_med_422.status_code == 422
    assert r_med_422.headers["content-security-policy"] == SCRIPT_CSP
    _assert_only_enhance_script(r_med_422.text)

    r_iss_422 = c.post("/issues/pa", data={"action": "create", "title": ""}, headers=POST)
    assert r_iss_422.status_code == 422
    assert r_iss_422.headers["content-security-policy"] == SCRIPT_CSP
    _assert_only_enhance_script(r_iss_422.text)

    # All other HTML pages retain strict CSP (no script-src) and zero <script> tags
    for other in ("/", "/review", f"/review/pa/{doc_id}", "/trends", "/duplicates", "/mappings", "/sources", "/phone", "/briefs", "/possibilities", "/garmin", "/inventory", "/spot-check"):
        r = c.get(other)
        assert r.status_code in (200, 303), (other, r.status_code)
        assert r.headers["content-security-policy"] == CSP, other
        if r.status_code == 200:
            assert "<script" not in r.text.lower(), other


def test_strict_csp_on_errors_and_spoofed_routes_even_on_script_paths(fx, monkeypatch):
    _, c = _client(fx)

    # 421 Wrong host on script-enabled pages -> strict CSP
    for path in ("/medications", "/issues", "/setup", "/setup/run/extract"):
        r_host = c.get(path, headers={"Host": "evil.example"})
        assert r_host.status_code == 421 and r_host.headers["content-security-policy"] == CSP

    # 403 Wrong origin on POST /medications/pa, /issues/pa, and /setup/tasks/inventory -> strict CSP
    for path in ("/medications/pa", "/issues/pa", "/setup/tasks/inventory"):
        r_origin = c.post(path, data={"action": "add"})
        assert r_origin.status_code == 403 and r_origin.headers["content-security-policy"] == CSP

    # 403 missing session cookie in real mode -> strict CSP
    _, real_c = _client(fx, mode="real")
    for path in ("/medications", "/issues", "/setup", "/setup/run/extract"):
        r_auth = real_c.get(path)
        assert r_auth.status_code == 403 and r_auth.headers["content-security-policy"] == CSP

    # 500 internal error on /medications and /issues -> strict CSP
    def boom(*_a, **_kw):
        raise RuntimeError("synthetic boom")

    monkeypatch.setattr(medications, "page_model", boom)
    r_500 = c.get("/medications")
    assert r_500.status_code == 500 and r_500.headers["content-security-policy"] == CSP

    # Spoofed CSP on unrelated route or over-permissive CSP on /medications is forced back to strict CSP
    app = create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures"))

    @app.get("/elsewhere")
    async def elsewhere():
        return PlainTextResponse("x", headers={"Content-Security-Policy": SCRIPT_CSP})

    @app.get("/medications/pa/bad")
    async def bad_subpath():
        return PlainTextResponse("x", headers={"Content-Security-Policy": SCRIPT_CSP})

    tc = TestClient(app, base_url=ORIGIN)
    assert tc.get("/elsewhere").headers["content-security-policy"] == CSP
    assert tc.get("/medications/pa/bad").headers["content-security-policy"] == CSP


# ---- app.css tokens and slider styling -------------------------------------------------


def test_app_css_has_placeholder_contrast_tokens_chips_and_separate_slider_fallback():
    css = APP_CSS.read_text(encoding="utf-8")
    assert "color-scheme: light dark;" in css
    # Placeholders take the faintest ink, which test_visual_design holds to 4.5:1 on every field surface.
    assert "input::placeholder, textarea::placeholder { color: var(--ink-3);" in css
    assert ".chip-row" in css
    assert re.search(r"button\.chip \{[^}]*min-block-size: 32px;", css)
    assert ".severity-control" in css
    assert "accent-color: var(--accent);" in css
    assert "@supports not (accent-color: var(--accent))" in css
    assert "::-webkit-slider-runnable-track" in css
    assert "::-webkit-slider-thumb" in css
    assert "::-moz-range-track" in css
    assert "::-moz-range-progress" in css
    assert "::-moz-range-thumb" in css
    # Never comma-join WebKit and Firefox pseudo-selectors
    assert not re.search(r"::-webkit-slider-[^{]*::-moz-range-", css)
    assert not re.search(r"::-moz-range-[^{]*::-webkit-slider-", css)


# ---- Issues & Check-ins ----------------------------------------------------------------


def test_issues_plain_english_labels_hints_slider_chips_and_unique_ids(fx):
    _, c = _client(fx)
    for title in ("Left zindle pain", "Right knee stiffness"):
        r = c.post("/issues/pa", data={"action": "create", "title": title, "onset": "2026-01"}, headers=POST)
        assert r.status_code == 303

    page = c.get("/issues").text
    _assert_only_enhance_script(page)
    _assert_unique_ids_and_refs(page)

    plain = unescape(page)
    for label in (
        "What is this health issue called?",
        "Which part of the body is it about?",
        "Where exactly?",
        "When did it first start?",
        "Background notes",
        "How bad is it right now? (0–10)",
        "What does it feel like? (character)",
        "Morning stiffness (minutes)",
        "What seemed to trigger or worsen it?",
        "What helped?",
        "What is harder to do?",
        "What did you try for it?",
        "Other notes",
        "Skip pain/symptom rating for this check-in",
    ):
        assert label in plain

    # Range slider + output + anchors + omit checkbox
    assert 'type="range"' in page
    assert 'min="0" max="10" step="1"' in page
    assert 'class="severity-anchors"' in page
    for anchor in ("0 None", "3 Mild", "5 Moderate", "7 Severe", "10 Worst"):
        assert anchor in plain
    assert 'name="severity_omit" value="1"' in page

    # Clickable sensation and trigger chips (type="button")
    for chip in ("dull ache", "sharp", "throbbing", "burning", "tight", "stiff", "tingling"):
        assert f'data-chip-mode="append" data-chip-value="{chip}"' in page
    for chip in ("running", "walking", "stairs", "standing", "sitting", "weather", "stress", "poor sleep"):
        assert f'data-chip-mode="append" data-chip-value="{chip}"' in page
    assert re.search(r'<button type="button" class="chip"[^>]*data-chip-target="chk-is-[^"]+-character"', page)
    assert re.search(r'<button type="button" class="chip"[^>]*data-chip-target="chk-is-[^"]+-triggers"', page)


def test_checkin_severity_omit_and_no_js_submission(fx):
    _, c = _client(fx)
    assert c.post("/issues/pa", data={"action": "create", "title": "Left zindle pain"}, headers=POST).status_code == 303
    iid = next(iter(issues.load(fx.data_root, "pa").issues.values()))["issue_id"]

    # Browser submits slider default "0" or "5" with severity_omit="1" and another field -> severity stored as None
    r_omit = c.post(
        "/issues/pa",
        data={
            "action": "checkin",
            "issue_id": iid,
            "severity": "5",
            "severity_omit": "1",
            "character": "dull ache, tight",
            "triggers": "stairs",
        },
        headers=POST,
    )
    assert r_omit.status_code == 303 and "msg=checkin_logged" in r_omit.headers["location"]

    # severity_omit="1" with all other fields empty is still refused
    r_empty = c.post(
        "/issues/pa",
        data={"action": "checkin", "issue_id": iid, "severity": "0", "severity_omit": "1"},
        headers=POST,
    )
    assert r_empty.status_code == 422 and "at least one field" in unescape(r_empty.text)

    # No-JS check-in with severity="0" and no severity_omit stores 0
    r_zero = c.post(
        "/issues/pa",
        data={"action": "checkin", "issue_id": iid, "severity": "0"},
        headers=POST,
    )
    assert r_zero.status_code == 303 and "msg=checkin_logged" in r_zero.headers["location"]

    checkins = issues.load(fx.data_root, "pa").ordered_checkins()
    assert [(ck["severity_0_10"], ck["character"], ck["triggers"]) for ck in checkins] == [
        (None, "dull ache, tight", "stairs"),
        (0, None, None),
    ]


# ---- Medications -----------------------------------------------------------------------


def test_medications_sections_plain_english_labels_unit_chips_and_unique_ids(fx, run):
    confirm_settings(fx)
    _, c = _client(fx)
    # Add two active items, one stopped past item, one not-started item, and one agent proposal
    assert c.post(
        "/medications/pa",
        data={"action": "add", "name": "Atorvastatin", "item_kind": "rx", "date": "2026-01-05", "dose_amount": "20", "dose_unit": "mg"},
        headers=POST,
    ).status_code == 303
    assert c.post(
        "/medications/pa",
        data={"action": "add", "name": "Magnesium", "item_kind": "supplement", "date": "2026-01-06", "dose_amount": "200", "dose_unit": "mg"},
        headers=POST,
    ).status_code == 303
    assert c.post(
        "/medications/pa",
        data={"action": "add", "name": "Ibuprofen", "item_kind": "otc", "date": "2025-11-01", "dose_amount": "200", "dose_unit": "mg"},
        headers=POST,
    ).status_code == 303
    ibu_id = next(k for k, v in medications.load(fx.data_root, "pa").items.items() if v["name_entered"] == "Ibuprofen")
    assert c.post(
        "/medications/pa",
        data={"action": "stop", "item_id": ibu_id, "date": "2025-12-01", "stop_reason": "stomach upset", "side_effect": "yes"},
        headers=POST,
    ).status_code == 303
    assert c.post(
        "/medications/pa",
        data={"action": "add", "name": "Zinc", "item_kind": "supplement"},
        headers=POST,
    ).status_code == 303

    rebuild.run_rebuild(fx.ctx, fx.cfg)
    assert run(fx.ctx, "regimen", "propose", "pa", "Vitamin D3", "--kind", "supplement", "--dose", "1000", "--unit", "IU", "--start", "2024")[0] == 0
    rebuild.run_rebuild(fx.ctx, fx.cfg)

    page = c.get("/medications").text
    _assert_only_enhance_script(page)
    _assert_unique_ids_and_refs(page)

    plain = unescape(page)
    # Separated Currently taking vs Past medications sections
    assert '<section id="current">' in page
    assert "<h2>Currently taking</h2>" in plain
    assert '<section id="past"' in page
    assert "<h2>Past medications</h2>" in plain
    assert "Start again, or for the first time" in plain
    assert "Dose & medication history" in plain
    assert "<strong>side effect</strong>" in page
    assert page.index('id="current"') < page.index('id="past"')

    # Plain-English labels and helper text
    for label in (
        "Type of item",
        "Form & how you take it",
        "Active ingredients (optional)",
        "Only for multi-ingredient supplements (one per line). Leave blank for a single drug.",
        "Timing note (optional)",
        "Why you take it (optional)",
        "Why you stopped (optional)",
    ):
        assert label in plain

    # Clickable unit chips (mg, mcg, IU, mL) targeting each form's unique dose_unit input
    for unit in ("mg", "mcg", "IU", "mL"):
        assert f'data-chip-mode="replace" data-chip-value="{unit}"' in page
    assert 'data-chip-target="add-dose_unit"' in page
    assert re.search(r'data-chip-target="change-it-[^"]+-dose_unit"', page)
    assert re.search(r'data-chip-target="start-it-[^"]+-dose_unit"', page)
    assert re.search(r'data-chip-target="rec-add-proposed:[^"]+-dose_unit"', page)

    # Full no-JS POST submission still works from the redesigned fields
    r_add = c.post(
        "/medications/pa",
        data={
            "action": "add",
            "name": "Vitamin B12",
            "item_kind": "vitamin",
            "form_route": "lozenge, under tongue",
            "date": "2026-02-01",
            "dose_amount": "1000",
            "dose_unit": "mcg",
            "frequency": "once a day",
            "frequency_text": "with breakfast",
            "reason": "energy",
        },
        headers=POST,
    )
    assert r_add.status_code == 303 and "msg=med_added" in r_add.headers["location"]
    log = medications.load(fx.data_root, "pa")
    b12 = next(v for v in log.items.values() if v["name_entered"] == "Vitamin B12")
    assert log.open[b12["item_id"]]["dose_unit"] == "mcg"
