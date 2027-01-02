"""Tests for the action-oriented Home Dashboard and backup status tracking (Phase 2 PR 2)."""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from markupsafe import escape

from diagnoser import backup, events, inventory, issues, medications, rebuild, regimen, safety_rules
from diagnoser.errors import UserError
from diagnoser.fixtures import demo_fixtures, stage_review_demo, write_demo_history
from diagnoser.fixtures_tracking import ISSUE as DEMO_ISSUE
from diagnoser.layout import check_layout
from diagnoser.serve import dashboard
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import CSP, ServeState

PORT = 54332
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}


def _client(fx, mode: str = "real"):
    state = ServeState(ctx=fx.ctx, port=PORT, mode=mode)
    c = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    if mode == "real":
        assert c.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return state, c


def _write_verified_doc(root, profile: str, doc_id: str, doc_date: str, follow_ups: list[dict] | None = None, source_kind: str = "digital") -> None:
    vdir = root / "verified" / profile
    vdir.mkdir(parents=True, exist_ok=True)
    doc = {
        "doc_id": doc_id,
        "source_kind": source_kind,
        "doc_type": "visit_note",
        "doc_date": doc_date,
        "pages": 1,
        "revision": 1,
        "machine": "desktop",
        "verified_at": f"{doc_date}T10:00:00Z",
    }
    if follow_ups:
        doc["follow_ups"] = follow_ups
    if source_kind == "fhir":
        doc["lab_results"] = [
            {"page": 1, "analyte_raw": "TSH", "value_raw": "2.1", "value_num": 2.1, "unit_raw": "mIU/L"}
        ]
    (vdir / f"{doc_id}.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def test_dashboard_cards_and_anchors(fx):
    root = fx.data_root
    today = date.today()
    overdue_day = (today - timedelta(days=10)).isoformat()
    soon_day = (today + timedelta(days=5)).isoformat()
    later_day = (today + timedelta(days=90)).isoformat()
    old_confirm = (today - timedelta(days=45)).isoformat()

    # Active issues + check-in for pa
    issues.act(root, "pa", {"action": "create", "title": "Right knee stiffness", "body_site": "right knee"}, "desktop")
    pa_book = issues.load(root, "pa")
    pa_issue_id = next(iter(pa_book.issues.values()))["issue_id"]
    issues.act(root, "pa", {"action": "checkin", "issue_id": pa_issue_id, "severity": "4", "character": "tight"}, "desktop")

    # Medications: 1 current item + stale (>30 days) confirmation
    medications.act(root, "pa", {"action": "add", "name": "SynthVitamin", "item_kind": "vitamin", "date": "2026-01-10", "dose_amount": "10", "dose_unit": "mg"}, "desktop")
    events.append(root, "pa", "desktop", events.new(regimen.CONFIRMED, f"{old_confirm}T10:00:00Z", date=old_confirm, items=[]))

    # Open follow-ups (4 open -> preview shows top 3 soonest due: 1 overdue, 1 due soon, 2 upcoming)
    _write_verified_doc(
        root,
        "pa",
        "aaaa1111bbbb2222",
        "2026-10-01",
        follow_ups=[
            {"page": 1, "text": "Repeat TSH panel", "due_by": overdue_day, "status": "open"},
            {"page": 1, "text": "Follow-up lipid check", "due_by": soon_day, "status": "open"},
            {"page": 1, "text": "Annual eye exam", "due_by": later_day, "status": "open"},
            {"page": 1, "text": "Dental cleaning note", "due_by": None, "status": "open"},
        ],
    )
    # 1 FHIR doc waiting for spot-check
    _write_verified_doc(root, "pa", "cccc3333dddd4444", "2026-10-02", source_kind="fhir")

    # 2 staged docs waiting for review + mixed-root inventory pending
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    stage_review_demo(fx)

    rebuild.run_rebuild(fx.ctx, fx.cfg)

    state, c = _client(fx)
    r = c.get("/")
    assert r.status_code == 200
    assert r.headers["content-security-policy"] == CSP
    assert "<script" not in r.text.lower()

    # Dashboard grid & all 5 cards present
    assert 'class="dashboard-grid"' in r.text
    for card_id in ("dash-issues", "dash-medications", "dash-followups", "dash-records", "dash-backup"):
        assert f'id="{card_id}"' in r.text

    # Active issues + quick "Log a check-in" CTA + matching anchor on /issues
    assert "Right knee stiffness" in r.text
    assert "Log a check-in" in r.text
    assert f'/issues?profile=pa#checkin-{pa_issue_id}' in r.text
    r_iss = c.get("/issues?profile=pa")
    assert r_iss.status_code == 200
    assert len(re.findall(rf'id="checkin-{re.escape(pa_issue_id)}"', r_iss.text)) == 1

    # Medications confirmation due + CTA + matching #confirm anchor on /medications
    assert "Confirmation due" in r.text
    assert "Due for monthly confirmation" in r.text
    assert '/medications?profile=pa#confirm' in r.text
    r_med = c.get("/medications?profile=pa")
    assert r_med.status_code == 200 and 'id="confirm"' in r_med.text

    # Confirm medications now, with everything the page shows unticked -> dashboard switches to Confirmed / fresh
    shown = re.findall(r'name="shown" value="([^"]+)"', r_med.text)
    assert shown
    assert c.post("/medications/pa", data={"action": "confirm", "shown": shown}, headers=POST).status_code == 303
    r_fresh = c.get("/")
    assert "Confirmed" in r_fresh.text and "0 days ago" in r_fresh.text
    assert "Due for monthly confirmation" not in r_fresh.text

    # Open follow-ups counts & top 3 preview (fx already seeds 1 overdue follow-up from 2025-06-14)
    assert "2 overdue" in r.text and "1 due soon" in r.text
    assert "Repeat lipid panel in 3 months" in r.text
    assert "Repeat TSH panel" in r.text
    assert "Follow-up lipid check" in r.text
    assert "Annual eye exam" not in r.text  # 4th item excluded from top-3 preview
    assert "Dental cleaning note" not in r.text  # 5th item excluded from top-3 preview
    assert '/trends?profile=pa#follow-ups' in r.text

    # Records waiting (review, spot-check, inventory assign)
    assert "2 document(s) wait" in r.text
    assert "1 imported health record (FHIR) waits for spot-check" in r.text
    assert 'href="/review"' in r.text
    assert 'href="/spot-check"' in r.text
    assert 'href="/inventory#assign"' in r.text

    # Collapsible machine status preserves existing sections
    assert '<details id="machine-status"' in r.text
    for sec in ("agent-data", "encryption", "layout", "inventory", "profiles"):
        assert f'id="{sec}"' in r.text
    assert "Open the inventory" in r.text


def test_dashboard_profile_switching_isolates_health_items(fx):
    root = fx.data_root
    issues.act(root, "pa", {"action": "create", "title": "Alpha Zindle Issue"}, "desktop")
    issues.act(root, "pb", {"action": "create", "title": "Beta Shoulder Issue"}, "desktop")
    medications.act(root, "pa", {"action": "add", "name": "AlphaMed", "item_kind": "rx", "date": "2026-02-01"}, "desktop")
    medications.act(root, "pb", {"action": "add", "name": "BetaMed", "item_kind": "supplement", "date": "2026-02-01"}, "desktop")
    medications.act(root, "pb", {"action": "add", "name": "BetaMedTwo", "item_kind": "otc", "date": "2026-02-02"}, "desktop")
    _write_verified_doc(root, "pa", "aaaa000011112222", "2026-10-05", follow_ups=[{"page": 1, "text": "Alpha follow up task", "status": "open"}])
    _write_verified_doc(root, "pb", "bbbb000011112222", "2026-10-05", follow_ups=[{"page": 1, "text": "Beta follow up task", "status": "open"}])
    rebuild.run_rebuild(fx.ctx, fx.cfg)

    _, c = _client(fx)

    r_pa = c.get("/")
    assert r_pa.status_code == 200
    assert "Alpha Zindle Issue" in r_pa.text and "Beta Shoulder Issue" not in r_pa.text
    assert "Alpha follow up task" in r_pa.text and "Beta follow up task" not in r_pa.text
    assert "<strong>1</strong> item currently taken." in r_pa.text

    # Switch via POST /profile/switch
    r_sw = c.post("/profile/switch", data={"profile": "pb", "next": "/"}, headers=POST)
    assert r_sw.status_code == 303 and r_sw.headers["location"] == "/"

    r_pb = c.get("/")
    assert r_pb.status_code == 200
    assert "Beta Shoulder Issue" in r_pb.text and "Alpha Zindle Issue" not in r_pb.text
    assert "Beta follow up task" in r_pb.text and "Alpha follow up task" not in r_pb.text
    assert "<strong>2</strong> items currently taken." in r_pb.text
    assert '/issues?profile=pb#checkin-' in r_pb.text
    assert '/medications?profile=pb#confirm' in r_pb.text
    assert '/trends?profile=pb#follow-ups' in r_pb.text

    # Explicit ?profile=pa overrides cookie
    r_pa2 = c.get("/?profile=pa")
    assert r_pa2.status_code == 200
    assert "Alpha Zindle Issue" in r_pa2.text and "Beta Shoulder Issue" not in r_pa2.text


def test_backup_status_recorded_under_local_without_leaking_dest_path(fx, tmp_path):
    import pyrage

    ident = pyrage.x25519.Identity.generate()
    cfg = fx.ctx.load()
    cfg.backup_recipients = [str(ident.to_public())]
    fx.ctx.save(cfg)

    state, c = _client(fx)
    r_before = c.get("/")
    assert r_before.status_code == 200
    assert "no backup has been recorded on this machine yet" in r_before.text
    assert backup.last_status(fx.ctx) is None

    dest = tmp_path / "ExternalUSBDrive" / "SecretMountName"
    dest.mkdir(parents=True)
    before_date = date.today().isoformat()
    backup.run_backup(fx.ctx, cfg, dest)
    after_date = date.today().isoformat()

    status_path = fx.ctx.local / "backup_status.json"
    assert status_path.is_file()
    assert not (fx.data_root / "backup_status.json").exists()
    assert not (fx.data_root / "private" / "backup_status.json").exists()
    assert check_layout(fx.data_root).ok

    raw = status_path.read_text(encoding="utf-8")
    assert "ExternalUSBDrive" not in raw and "SecretMountName" not in raw and str(dest) not in raw
    parsed = backup.last_status(fx.ctx)
    assert parsed is not None
    assert parsed["last_backup_date"] in {before_date, after_date}
    assert parsed["machine"] == cfg.machine_id
    assert isinstance(parsed["files"], int) and parsed["files"] > 0
    assert isinstance(parsed["size_bytes"], int) and parsed["size_bytes"] > 0

    r_after = c.get("/")
    assert r_after.status_code == 200
    assert "Last backed up" in r_after.text
    assert "today" in r_after.text
    assert "ExternalUSBDrive" not in r_after.text and "SecretMountName" not in r_after.text

    # Corrupt backup_status.json degrades calmly (the shared record, if any, still counts; with both damaged there is none)
    status_path.write_text("{broken json", encoding="utf-8")
    assert backup.last_status(fx.ctx)["source"] == "shared"
    (fx.data_root / "private" / backup.SHARED_FILE).write_text("{broken json", encoding="utf-8")
    assert backup.last_status(fx.ctx) is None
    assert c.get("/").status_code == 200


def test_backup_status_uses_local_date_across_utc_midnight(fx, monkeypatch):
    # Real clock check: last_backup_at (tz-aware) takes precedence over a tomorrow last_backup_date
    status_path = fx.ctx.local / "backup_status.json"
    status_path.parent.mkdir(parents=True, exist_ok=True)
    now_utc = datetime.now(timezone.utc).replace(microsecond=0)
    local_today = now_utc.astimezone().date()
    status_path.write_text(
        json.dumps(
            {
                "last_backup_at": now_utc.isoformat().replace("+00:00", "Z"),
                "last_backup_date": (local_today + timedelta(days=1)).isoformat(),
                "machine": fx.cfg.machine_id,
                "files": 4,
                "size_bytes": 2048,
            }
        ),
        encoding="utf-8",
    )
    summary = dashboard._backup_summary(fx.ctx, fx.cfg)
    assert summary["days_ago"] == 0

    _, c = _client(fx)
    r = c.get("/")
    assert r.status_code == 200
    assert "today" in r.text

    # Deterministic UTC-vs-local evening check (19:06 EST = 2026-12-07 local / 2026-12-08T00:06:00Z UTC)
    est = timezone(timedelta(hours=-5))

    class FakeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            base = cls(2026, 12, 8, 0, 6, 0, tzinfo=timezone.utc)
            return base if tz is None else base.astimezone(tz)

        @classmethod
        def fromisoformat(cls, date_string):
            dt = datetime.fromisoformat(date_string)
            return cls(
                dt.year,
                dt.month,
                dt.day,
                dt.hour,
                dt.minute,
                dt.second,
                dt.microsecond,
                tzinfo=dt.tzinfo,
                fold=dt.fold,
            )

        def astimezone(self, tz=None):
            converted = super().astimezone(est if tz is None else tz)
            return FakeDatetime(
                converted.year,
                converted.month,
                converted.day,
                converted.hour,
                converted.minute,
                converted.second,
                converted.microsecond,
                tzinfo=converted.tzinfo,
                fold=converted.fold,
            )

        def replace(self, *args, **kwargs):
            replaced = super().replace(*args, **kwargs)
            return FakeDatetime(
                replaced.year,
                replaced.month,
                replaced.day,
                replaced.hour,
                replaced.minute,
                replaced.second,
                replaced.microsecond,
                tzinfo=replaced.tzinfo,
                fold=replaced.fold,
            )

    class FakeDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 7)

    monkeypatch.setattr(backup, "datetime", FakeDatetime)
    monkeypatch.setattr(dashboard, "datetime", FakeDatetime)
    monkeypatch.setattr(dashboard, "date", FakeDate)

    recorded = backup.record_backup_status(fx.ctx, fx.cfg, 12, 4096)
    assert recorded["last_backup_at"] == "2026-12-08T00:06:00Z"
    assert recorded["last_backup_date"] == "2026-12-07"

    # Legacy status with UTC date ("2026-12-08") but accurate UTC timestamp still shows "today" (days_ago == 0)
    status_path.write_text(
        json.dumps(
            {
                "last_backup_at": "2026-12-08T00:06:00Z",
                "last_backup_date": "2026-12-08",
                "machine": fx.cfg.machine_id,
                "files": 12,
                "size_bytes": 4096,
            }
        ),
        encoding="utf-8",
    )
    summary_est = dashboard._backup_summary(fx.ctx, fx.cfg)
    assert summary_est["days_ago"] == 0
    r_est = c.get("/")
    assert r_est.status_code == 200
    assert "Today" in r_est.text
    assert "today (8 Dec 2026)" in r_est.text

    # Status with only last_backup_at resolves local date in last_status()
    status_path.write_text(
        json.dumps({"last_backup_at": "2026-12-08T00:06:00Z", "machine": fx.cfg.machine_id, "files": 12, "size_bytes": 4096}),
        encoding="utf-8",
    )
    parsed_only_at = backup.last_status(fx.ctx)
    assert parsed_only_at is not None
    assert parsed_only_at["last_backup_date"] == "2026-12-07"
    assert dashboard._backup_summary(fx.ctx, fx.cfg)["days_ago"] == 0


@pytest.mark.parametrize("damage", ["not_db", "truncated"])
def test_corrupt_cache_db_degrades_calmly_on_home_and_allows_rebuild(fx, damage):
    write_demo_history(fx)
    issues.act(fx.data_root, "pa", {"action": "create", "title": "Calm Fallback Issue"}, "desktop")
    rebuild.run_rebuild(fx.ctx, fx.cfg)

    db = fx.ctx.cache_db
    db.write_bytes(b"not a database " * 400 if damage == "not_db" else db.read_bytes()[:8192])

    state, c = _client(fx)
    r = c.get("/")
    assert r.status_code == 200
    assert r.headers["content-security-policy"] == CSP
    assert "Calm Fallback Issue" in r.text
    assert "Your records database isn't ready yet" in r.text

    m = dashboard.build_model(state, fx.cfg, "pa")
    assert m["cache_ready"] is False
    assert m["follow_ups_open_count"] == 0

    # Rebuild replaces the damaged cache cleanly (no leaked open SQLite handle on Windows)
    rebuild.run_rebuild(fx.ctx, fx.cfg)
    assert c.get("/").status_code == 200
    m2 = dashboard.build_model(state, fx.cfg, "pa")
    assert m2["cache_ready"] is True


def test_machine_status_collapses_once_agent_settings_confirmed(fx):
    state, c = _client(fx)
    r_unconfirmed = c.get("/")
    assert r_unconfirmed.status_code == 200
    assert "Do you use Claude or Antigravity on this computer?" in r_unconfirmed.text
    assert re.search(r'<details id="machine-status"[^>]*\bopen\b', r_unconfirmed.text)

    assert c.post(
        "/settings/agent-data",
        data={"claude_training_off": "on", "antigravity_telemetry_off": "on"},
        headers=POST,
    ).status_code == 303

    r_confirmed = c.get("/")
    assert r_confirmed.status_code == 200
    assert "Do you use Claude or Antigravity on this computer?" not in r_confirmed.text
    assert '<details id="machine-status" class="machine-status">' in r_confirmed.text


def test_fixtures_mode_dashboard_smoke(tmp_path):
    dfx = demo_fixtures(tmp_path)
    state = ServeState(ctx=dfx.ctx, port=PORT, mode="fixtures")
    c = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)

    r = c.get("/")
    assert r.status_code == 200
    assert r.headers["content-security-policy"] == CSP
    assert "<script" not in r.text.lower()
    assert 'class="dashboard-grid"' in r.text
    assert "Left zindle pain" in r.text
    assert "Log a check-in" in r.text
    assert f'/issues?profile=pa#checkin-{DEMO_ISSUE}' in r.text
    assert "Repeat the lipid panel" in r.text

    # Switch to spouse profile pb
    r_pb = c.get("/?profile=pb")
    assert r_pb.status_code == 200
    assert "Stiff shoulder" in r_pb.text
    assert "Left zindle pain" not in r_pb.text


@pytest.mark.parametrize(
    "payload",
    [
        {"last_backup_date": "2026-12-01", "files": "three", "size_bytes": 100},
        {"last_backup_date": "2026-12-01", "files": 3, "size_bytes": "big"},
        {"last_backup_date": "2026-12-01", "files": [1], "size_bytes": 100},
        {"last_backup_date": "2026-12-01", "files": True, "size_bytes": 100},
        {"last_backup_date": "2026-12-01", "files": -2, "size_bytes": 100},
        {"last_backup_date": "not-a-date", "last_backup_at": "nope", "files": 3, "size_bytes": 100},
        {"last_backup_date": "2026-13-45", "files": 3, "size_bytes": 100},
    ],
)
def test_corrupt_backup_status_fields_degrade_calmly(fx, monkeypatch, payload):
    status_path = fx.ctx.local / "backup_status.json"
    status_path.parent.mkdir(parents=True, exist_ok=True)
    status_path.write_text(json.dumps(payload), encoding="utf-8")

    assert backup.last_status(fx.ctx) is None

    _, c = _client(fx)
    r = c.get("/")
    assert r.status_code == 200
    assert "Last backed up" not in r.text
    assert "()" not in r.text
    assert "No backup key set yet" in r.text

    # Also verify dashboard._backup_summary handles bad field types if last_status is mocked directly
    monkeypatch.setattr(backup, "last_status", lambda _ctx: payload)
    r2 = c.get("/")
    assert r2.status_code == 200
    assert "()" not in r2.text
    if payload["last_backup_date"] == "2026-12-01":
        assert "Last backed up" in r2.text
        expected_files = payload["files"] if isinstance(payload["files"], int) and not isinstance(payload["files"], bool) and payload["files"] >= 0 else 0
        assert f"{expected_files} file(s)," in r2.text
    else:
        assert "Last backed up" not in r2.text
        assert "No backup key set yet" in r2.text


def test_home_medication_confirm_shows_list_and_confirms(fx):
    root = fx.data_root
    old_confirm = (date.today() - timedelta(days=45)).isoformat()
    medications.act(
        root,
        "pa",
        {"action": "add", "name": "SynthVitamin", "item_kind": "vitamin", "date": "2026-01-10", "dose_amount": "10", "dose_unit": "mg"},
        "desktop",
    )
    events.append(root, "pa", "desktop", events.new(regimen.CONFIRMED, f"{old_confirm}T10:00:00Z", date=old_confirm, items=[]))
    item_id = next(iter(medications.load(root, "pa").items))

    _, c = _client(fx)
    r = c.get("/?profile=pa")
    assert r.status_code == 200
    assert 'id="home-med-confirm"' in r.text
    assert "SynthVitamin" in r.text
    assert f'value="{item_id}"' in r.text
    assert "Confirmation due" in r.text

    post = c.post(
        "/medications/pa",
        data={"action": "confirm", "return_to": "home", "items": [item_id], "shown": re.findall(r'name="shown" value="([^"]+)"', r.text)},
        headers=POST,
    )
    assert post.status_code == 303
    assert post.headers["location"] == "/?profile=pa&msg=med_confirmed#dash-medications"

    r_after = c.get("/?profile=pa&msg=med_confirmed")
    assert r_after.status_code == 200
    assert "Current list confirmed for today." in r_after.text
    assert "Confirmation due" not in r_after.text
    assert not medications.page_model(root, "pa")["stale"]


def test_home_quick_note_draft_and_confirm(fx):
    root = fx.data_root
    issues.act(root, "pa", {"action": "create", "title": "Left knee pain", "body_site": "left knee"}, "desktop")
    issue_id = next(iter(issues.load(root, "pa").issues.values()))["issue_id"]
    (root / "private" / "identities.json").write_text(
        json.dumps({"profiles": {"pa": {"names": ["Alex Rivera"], "identifiers": [], "phones": [], "addresses": [], "emails": []}}}),
        encoding="utf-8",
    )

    _, c = _client(fx)
    r = c.get("/?profile=pa")
    assert r.status_code == 200
    assert 'id="home-quick-note"' in r.text

    # Empty note refused with 422
    r_empty = c.post("/home/quick-note/pa", data={"action": "draft", "note": "   "}, headers=POST)
    assert r_empty.status_code == 422
    assert "Type a quick note first" in r_empty.text

    # Draft parses deterministically and writes nothing
    r_draft = c.post(
        "/home/quick-note/pa",
        data={"action": "draft", "note": "left knee 6/10 after stairs, took ibuprofen"},
        headers=POST,
    )
    assert r_draft.status_code == 200
    assert 'id="home-quick-note-confirm"' in r_draft.text
    # Both forms come back at the card, not at the top of the page a screen above it
    assert r_draft.text.count('action="/home/quick-note/pa#home-quick-note"') == 2
    assert 'action="/home/quick-note/pa"' not in r_draft.text
    assert f'value="{issue_id}" selected' in r_draft.text
    assert 'name="severity" min="0" max="10" step="1" value="6"' in r_draft.text
    assert 'name="treatment" size="24" value="ibuprofen"' in r_draft.text
    assert len(issues.load(root, "pa").ordered_checkins()) == 0
    assert len(medications.load(root, "pa").items) == 0

    # Identifier in note refused on confirm with 422, preserving typed fields
    r_id = c.post(
        "/home/quick-note/pa",
        data={
            "action": "confirm",
            "issue_id": issue_id,
            "severity": "6",
            "triggers": "stairs",
            "treatment": "ibuprofen",
            "notes": "saw Alex Rivera today",
            "checkin_date": date.today().isoformat(),
        },
        headers=POST,
    )
    assert r_id.status_code == 422
    assert "Not saved:" in r_id.text
    assert "saw Alex Rivera today" in r_id.text
    assert len(issues.load(root, "pa").ordered_checkins()) == 0

    # Unknown issue refused
    r_bad_issue = c.post(
        "/home/quick-note/pa",
        data={"action": "confirm", "issue_id": "is-missing", "severity": "6", "notes": "left knee 6/10"},
        headers=POST,
    )
    assert r_bad_issue.status_code == 422
    assert "pick the issue this note is about" in r_bad_issue.text

    # Confirm writes check-in and leaves medication log untouched
    r_ok = c.post(
        "/home/quick-note/pa",
        data={
            "action": "confirm",
            "issue_id": issue_id,
            "severity": "6",
            "triggers": "stairs",
            "treatment": "ibuprofen",
            "notes": "left knee 6/10 after stairs, took ibuprofen",
            "checkin_date": date.today().isoformat(),
        },
        headers=POST,
    )
    assert r_ok.status_code == 303
    checkins = issues.load(root, "pa").ordered_checkins()
    assert len(checkins) == 1
    assert r_ok.headers["location"] == f"/?profile=pa&msg=checkin_logged&undo={checkins[0]['event_id']}#home-quick-note"
    assert checkins[0]["severity_0_10"] == 6
    assert checkins[0]["treatment"] == "ibuprofen"
    assert len(medications.load(root, "pa").items) == 0


def _quick_note_setup(fx):
    root = fx.data_root
    issues.act(root, "pa", {"action": "create", "title": "Left knee pain", "body_site": "left knee"}, "desktop")
    _, c = _client(fx)
    note = "left knee 6/10 after stairs, took ibuprofen"
    drafted = c.post("/home/quick-note/pa", data={"action": "draft", "note": note}, headers=POST)
    form_id = re.search(r'name="form_id" value="([0-9a-f]{16})"', drafted.text).group(1)
    sent = {"action": "confirm", "issue_id": next(iter(issues.load(root, "pa").issues.values()))["issue_id"], "severity": "6",
            "triggers": "stairs", "treatment": "ibuprofen", "notes": note, "checkin_date": date.today().isoformat(), "form_id": form_id}
    return root, c, sent


def _later(monkeypatch, seconds):
    """The clock of the saved entries, moved on."""
    at = (datetime.now(timezone.utc) + timedelta(seconds=seconds)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    monkeypatch.setattr(events, "now", lambda: at)


@pytest.mark.parametrize("where", ["home", "issues"])
def test_a_second_press_logs_nothing_and_the_same_check_in_minutes_later_is_kept(fx, monkeypatch, where):
    root, c, sent = _quick_note_setup(fx)
    url = "/home/quick-note/pa" if where == "home" else "/issues/pa"
    sent = {k: v for k, v in sent.items() if k != "form_id"} | {"action": "confirm" if where == "home" else "checkin"}
    first, again = (c.post(url, data=sent, headers=POST) for _ in range(2))
    assert first.status_code == again.status_code == 303 and first.headers["location"] == again.headers["location"]  # the same Undo
    assert len(issues.load(root, "pa").ordered_checkins()) == 1
    c.post(url, data=sent | {"severity": "7"}, headers=POST)  # another answer is another check-in, however soon
    assert len(issues.load(root, "pa").ordered_checkins()) == 2
    _later(monkeypatch, 180)
    c.post(url, data=sent, headers=POST)
    assert len(issues.load(root, "pa").ordered_checkins()) == 3


def test_check_in_saved_is_said_only_while_the_check_in_is_on_that_persons_log(fx):
    root, c, sent = _quick_note_setup(fx)
    at = c.post("/home/quick-note/pa", data=sent, headers=POST).headers["location"]
    [checkin] = issues.load(root, "pa").ordered_checkins()
    bare = at.partition("#")[0]
    assert "Check-in saved." in c.get(at).text
    for other in (bare.replace("profile=pa", "profile=pb"), "/?profile=pa&msg=checkin_logged", f"/?profile=pa&msg=checkin_logged&undo=ev-{'0' * 16}"):
        page = c.get(other).text
        assert "Check-in saved." not in page and "Undo this check-in" not in page, other
    c.post("/issues/pa", data={"action": "remove_checkin", "checkin_id": checkin["event_id"]}, headers=POST)
    page = c.get(at).text  # the way back in the browser, or a reload, after the Undo
    assert "Check-in saved." not in page and "Undo this check-in" not in page


def _cant_read(*args, **kwargs):
    raise PermissionError(13, "Access is denied")


def test_a_quick_note_sent_twice_logs_once_and_offers_undo(fx):
    root, c, sent = _quick_note_setup(fx)
    first = c.post("/home/quick-note/pa", data=sent, headers=POST)
    again = c.post("/home/quick-note/pa", data=sent, headers=POST)
    assert first.status_code == again.status_code == 303 and again.headers["location"] == first.headers["location"]
    checkins = issues.load(root, "pa").ordered_checkins()
    assert len(checkins) == 1

    home = c.get(first.headers["location"]).text
    assert 'action="/issues/pa"' in home and f'name="checkin_id" value="{checkins[0]["event_id"]}"' in home and "Undo this check-in" in home
    assert "Undo this check-in" not in c.get("/?profile=pa").text
    assert c.post("/issues/pa", data={"action": "remove_checkin", "checkin_id": checkins[0]["event_id"]}, headers=POST).status_code == 303
    assert issues.load(root, "pa").ordered_checkins() == []
    # Sent again after the Undo, it is logged: the person is asking for it back.
    c.post("/home/quick-note/pa", data=sent, headers=POST)
    assert len(issues.load(root, "pa").ordered_checkins()) == 1


def test_a_quick_note_changed_and_sent_again_is_a_new_check_in(fx):
    root, c, sent = _quick_note_setup(fx)
    c.post("/home/quick-note/pa", data=sent, headers=POST)
    c.post("/home/quick-note/pa", data=sent | {"severity": "7"}, headers=POST)
    assert sorted(x["severity_0_10"] for x in issues.load(root, "pa").ordered_checkins()) == [6, 7]


def test_a_quick_note_keeps_the_words_when_the_issues_cant_be_read(fx, monkeypatch):
    root, c, sent = _quick_note_setup(fx)
    ticked = list(safety_rules.SIGNS.items())[:2]
    monkeypatch.setattr(issues, "load", _cant_read)
    r = c.post("/home/quick-note/pa", data=sent | {safety_rules.SIGN_FIELD + key: "1" for key, _ in ticked}, headers=POST)
    assert r.status_code == 422 and "a file couldn&#39;t be read or written; try again" in r.text
    assert "left knee 6/10 after stairs, took ibuprofen</textarea>" in r.text
    assert "You also typed: How bad: 6; Triggers: stairs; Treatment: ibuprofen;" in r.text
    assert "You had picked an issue. Pick it again before you log this." in r.text
    said = "You had ticked: " + "; ".join(str(escape(label)) for _, label in ticked) + ". Tick them again before you log this."
    assert said in r.text
    assert "Access is denied" not in r.text

    drafted = c.post("/home/quick-note/pa", data={"action": "draft", "note": "left knee worse"}, headers=POST)
    assert drafted.status_code == 422 and "left knee worse</textarea>" in drafted.text
    assert 'id="home-quick-note-confirm"' not in drafted.text


def test_home_says_the_medication_list_couldnt_be_read(fx, monkeypatch):
    root = fx.data_root
    medications.act(root, "pa", {"action": "add", "name": "SynthVitamin", "item_kind": "vitamin", "date": "2026-01-10"}, "desktop")
    item_id = next(iter(medications.load(root, "pa").items))
    _, c = _client(fx)
    listed = c.get("/?profile=pa").text
    assert "since 2026-01-10" in listed
    assert "Unticking alone doesn't stop an item." in listed and 'href="/medications?profile=pa#confirm"' in listed
    assert f'name="shown" value="{item_id} ' in listed

    def refused(*args, **kwargs):
        raise UserError("the medication log can't be read")

    for failure in (_cant_read, refused):
        monkeypatch.setattr(medications, "page_model", failure)
        home = c.get("/?profile=pa")
        assert home.status_code == 200 and "The medication list couldn't be read" in home.text.replace("&#39;", "'")
        assert 'id="home-med-confirm"' not in home.text and "Nothing is being taken" not in home.text
        assert "nothing is being taken" not in home.text

        # A page opened before the fault can't save "nothing is being taken" either.
        r = c.post("/medications/pa", data={"action": "confirm", "return_to": "home"}, headers=POST)
        assert (r.status_code, r.headers["location"]) == (303, "/?profile=pa#dash-medications")
        assert "Not saved:" in c.get("/?profile=pa").text
        assert medications.load(root, "pa").confirmed.get("pa") is None


def test_an_empty_confirmation_is_refused_when_the_page_didnt_show_a_current_item(fx):
    root = fx.data_root
    _, c = _client(fx)
    medications.act(root, "pa", {"action": "add", "name": "SynthVitamin", "item_kind": "vitamin", "date": "2026-01-10"}, "desktop")
    r = c.post("/medications/pa", data={"action": "confirm", "return_to": "home"}, headers=POST)
    assert r.status_code == 422 and "confirm it again" in r.text
    assert medications.load(root, "pa").confirmed.get("pa") is None
    shown = [i["shown"] for i in medications.page_model(root, "pa")["current"]]
    # Unticked on a page that showed it, the confirmation is the person's own words and is saved.
    r = c.post("/medications/pa", data={"action": "confirm", "return_to": "home", "shown": shown}, headers=POST)
    assert r.status_code == 303 and medications.load(root, "pa").confirmed.get("pa") is not None


def test_zero_profile_home_shows_calm_welcome_card(fx):
    root = fx.data_root
    (root / "private" / "profiles.toml").write_text("[profiles]\n", encoding="utf-8")
    _, c = _client(fx)
    r = c.get("/")
    assert r.status_code == 200
    assert 'id="welcome-first-person"' in r.text
    assert 'href="/setup#add-person"' in r.text
    assert "Add the first person" in r.text
    assert 'id="loose-ends"' not in r.text
    assert 'class="dashboard-grid"' not in r.text
    assert "private/profiles.toml" not in r.text


def test_agent_data_not_used_settles_ui_but_keeps_cli_gate_blocked(fx):
    from diagnoser import gates, setup_checklist
    from diagnoser.errors import GateRefused

    state, c = _client(fx)
    r_before = c.get("/")
    assert r_before.status_code == 200
    assert "Do you use Claude or Antigravity on this computer?" in r_before.text
    assert "I don't use Claude or Antigravity" in r_before.text

    r_opt = c.post("/settings/agent-data/not-used", headers=POST)
    assert r_opt.status_code == 303
    assert r_opt.headers["location"] == "/?msg=agent_not_used"

    saved = fx.ctx.load()
    assert saved.agent_settings.not_used is True
    assert saved.agent_settings.confirmed is False
    assert saved.agent_settings.settled is True
    with pytest.raises(GateRefused):
        gates.require_agent_settings(saved, what="query")

    r_after = c.get("/")
    assert r_after.status_code == 200
    assert "Do you use Claude or Antigravity on this computer?" not in r_after.text
    assert '<details id="machine-status" class="machine-status">' in r_after.text
    assert "You said that you don't use Claude or Antigravity on this computer" in r_after.text

    summary = setup_checklist.build_checklist(state, saved)
    agent_step = next(s for s in summary.steps if s.id == "agent_settings")
    assert agent_step.done is True
    assert agent_step.optional is True
    assert "AI tools can't read your records through Diagnoser" in agent_step.status_text

    # Confirming clears not_used
    assert c.post(
        "/settings/agent-data",
        data={"claude_training_off": "on", "antigravity_telemetry_off": "on"},
        headers=POST,
    ).status_code == 303
    confirmed_cfg = fx.ctx.load()
    assert confirmed_cfg.agent_settings.confirmed is True
    assert confirmed_cfg.agent_settings.not_used is False

    # Revoking clears both
    assert c.post("/settings/agent-data/revoke", headers=POST).status_code == 303
    revoked_cfg = fx.ctx.load()
    assert revoked_cfg.agent_settings.confirmed is False
    assert revoked_cfg.agent_settings.not_used is False


def test_home_scan_papers_redirects_and_preserves_setup_notice(fx, bitlocker, monkeypatch):
    from diagnoser import setup_papers, setup_waiting

    state, c = _client(fx)
    r_home = c.get("/")
    assert "Add new papers</button>" in r_home.text
    assert 'action="/home/scan-papers"' in r_home.text

    # 1. With unread files in raw roots, redirects to /setup/run/extract
    r_new = c.post("/home/scan-papers", headers=POST)
    assert r_new.status_code == 303
    assert r_new.headers["location"] == "/setup/run/extract"

    # 2. When caught up (no ready files, no waiting authors, no pending profiles), sets home_notice only
    state.set_setup_notice("ok", "setup sentinel")
    orig_preview = setup_papers.preview_extract
    orig_waiting = setup_waiting.waiting_for_owner
    orig_needs = inventory.needs_profile
    try:
        setup_papers.preview_extract = lambda cfg: setup_papers.ExtractPreview()
        setup_waiting.waiting_for_owner = lambda root, inv: 0
        inventory.needs_profile = lambda inv, owners: []
        assert c.post("/home/scan-papers", headers=POST).headers["location"] == "/inventory#pictures"  # the fixtures' photo
        monkeypatch.setattr(inventory, "undecided_pictures", lambda inv: [])
        r_none = c.post("/home/scan-papers", headers=POST)
        assert r_none.status_code == 303
        assert r_none.headers["location"] == "/"
    finally:
        setup_papers.preview_extract = orig_preview
        setup_waiting.waiting_for_owner = orig_waiting
        inventory.needs_profile = orig_needs

    assert "No new papers were found." in c.get("/").text
    assert state.pop_setup_notice() == ("ok", "setup sentinel")

    # 3. Portable machine with BitLocker off refuses cleanly via home_notice
    cfg = fx.ctx.load()
    cfg.portable = True
    fx.ctx.save(cfg)
    bitlocker(2)
    r_bl = c.post("/home/scan-papers", headers=POST)
    assert r_bl.status_code == 303
    assert r_bl.headers["location"] == "/"
    assert "BitLocker" in c.get("/").text


@pytest.mark.parametrize("after_the_scan", ["preview_extract", "waiting_for_owner"])
def test_a_fault_after_the_scan_is_a_notice_on_home_not_a_500(fx, monkeypatch, after_the_scan):
    from diagnoser import setup_actions, setup_checklist, setup_papers, setup_waiting

    state, c = _client(fx)
    monkeypatch.setattr(setup_actions, "run_inventory_action", lambda state, cfg: "counted")
    monkeypatch.setattr({"preview_extract": setup_papers, "waiting_for_owner": setup_waiting}[after_the_scan], after_the_scan, _cant_read)
    if after_the_scan == "waiting_for_owner":  # Home's checklist asks it too
        monkeypatch.setattr(setup_checklist, after_the_scan, _cant_read)
    r = c.post("/home/scan-papers", headers=POST)
    assert (r.status_code, r.headers["location"]) == (303, "/")
    assert "Couldn&#39;t check your folders for new papers" in c.get("/").text
    assert state.run_lock.acquire(blocking=False)


def test_home_says_the_issues_couldnt_be_read(fx, monkeypatch):
    from diagnoser import issues

    _, c = _client(fx)
    assert "No active issues recorded" in c.get("/?profile=pa").text

    def refused(*args, **kwargs):
        raise UserError("the issues can't be read")

    for failure in (_cant_read, refused):
        monkeypatch.setattr(issues, "page_model", failure)
        r = c.get("/?profile=pa")
        card = r.text.split('id="dash-issues"', 1)[1].split("</article>", 1)[0]
        assert r.status_code == 200 and "The issues couldn't be read just now" in card and "red flags" in card
        assert "No active issues" not in card and "0 active" not in card
