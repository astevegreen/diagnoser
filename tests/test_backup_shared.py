"""The backup's last-backup record and public keys are shared through the data root (SAF-6)."""

import dataclasses
import json
from datetime import date, timedelta

import pyrage
import pytest

from diagnoser import backup, doctor, keystore, setup_actions, setup_page
from diagnoser.backup import SHARED_FILE, STATUS_FILE, run_backup
from diagnoser.config import Context
from diagnoser.layout import check_layout


@pytest.fixture(autouse=True)
def no_keyring(monkeypatch):
    monkeypatch.setattr(keystore, "has_gemini_key", lambda: False)


def _key():
    ident = pyrage.x25519.Identity.generate()
    return str(ident), str(ident.to_public())


def _second_machine(fx, tmp_path):
    """Machine B: its own repo, machine-local folder and machine.toml, over A's data root; no backup key of its own."""
    ctx = Context(repo=tmp_path / "b" / "repo", app_data=tmp_path / "b" / "appdata", home=tmp_path / "b" / "home")
    cfg = dataclasses.replace(fx.ctx.load(), machine_id="laptop", backup_recipients=[], backup_destination=None)
    ctx.save(cfg)
    return ctx, cfg


@pytest.fixture
def usb(tmp_path):
    d = tmp_path / "usb"
    d.mkdir()
    return d


@pytest.fixture
def machine_a(fx):
    secret, public = _key()
    cfg = fx.ctx.load()
    cfg.backup_recipients = [public]
    fx.ctx.save(cfg)
    return fx.ctx, cfg, secret, public


def _client(ctx, port=54397):
    from fastapi.testclient import TestClient

    from diagnoser.serve.app import create_app
    from diagnoser.serve.page_base import ServeState

    origin = f"http://127.0.0.1:{port}"
    state = ServeState(ctx=ctx, port=port, mode="real")
    client = TestClient(create_app(state), base_url=origin, follow_redirects=False)
    assert client.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return client, {"Origin": origin}


def _write_shared(fx, **fields):
    (fx.data_root / "private" / SHARED_FILE).write_text(json.dumps(fields), encoding="utf-8")


def test_machine_b_sees_machine_a_backup_and_keys(fx, machine_a, usb, tmp_path):
    ctx_a, cfg_a, _secret, public = machine_a
    ctx_b, cfg_b = _second_machine(fx, tmp_path)
    assert backup.last_status(ctx_b) is None and backup.effective_recipients(cfg_b) == []

    run_backup(ctx_a, cfg_a, usb)

    a, b = backup.last_status(ctx_a), backup.last_status(ctx_b)
    assert b is not None and b["source"] == "shared"
    assert (b["last_backup_at"], b["last_backup_date"], b["machine"], b["files"]) == (
        a["last_backup_at"], a["last_backup_date"], cfg_a.machine_id, a["files"],
    )
    assert backup.effective_recipients(cfg_a) == [public] == backup.unconfirmed_recipients(cfg_b)
    assert backup.effective_recipients(cfg_b) == []  # listed for B, but not used until the owner confirms it there
    assert not (ctx_b.local / STATUS_FILE).exists()  # B recorded nothing of its own: it reads the shared file


def test_the_shared_file_holds_counts_a_manifest_hash_and_public_keys_only(fx, machine_a, usb):
    import hashlib
    import io
    import tarfile

    ctx, cfg, secret, public = machine_a
    run_backup(ctx, cfg, usb)
    raw = (fx.data_root / "private" / SHARED_FILE).read_text(encoding="utf-8")
    data = json.loads(raw)
    assert data["recipients"] == [public] and data["machine"] == cfg.machine_id
    assert data["files"] > 0 and data["size_bytes"] > 0
    assert secret not in raw and "AGE-SECRET-KEY" not in raw and str(usb) not in raw
    plain = pyrage.decrypt(next(usb.iterdir()).read_bytes(), [pyrage.x25519.Identity.from_str(secret)])
    with tarfile.open(fileobj=io.BytesIO(plain)) as tar:
        manifest = tar.extractfile("manifest.json").read()
    assert data["manifest_sha256"] == hashlib.sha256(manifest).hexdigest()
    assert json.loads((ctx.local / STATUS_FILE).read_text(encoding="utf-8"))["manifest_sha256"] == data["manifest_sha256"]
    assert check_layout(fx.data_root).ok and check_layout(fx.data_root).warnings == []


def test_machine_b_uses_a_shared_key_only_once_confirmed(fx, machine_a, usb, tmp_path):
    ctx_a, cfg_a, secret_a, public_a = machine_a
    ctx_b, cfg_b = _second_machine(fx, tmp_path)
    run_backup(ctx_a, cfg_a, usb)
    fp = backup.fingerprint(public_a)

    with pytest.raises(backup.UserError, match="haven't confirmed it on this computer") as caught:
        run_backup(ctx_b, cfg_b, usb)
    assert fp in str(caught.value) and public_a not in str(caught.value) and len(list(usb.iterdir())) == 1

    # With a key of its own, B backs up to that one only, says what it left out, and keeps the other listed.
    secret_b, public_b = _key()
    cfg_b.backup_recipients = [public_b]
    ctx_b.save(cfg_b)
    msg = run_backup(ctx_b, cfg_b, usb)
    assert f"encrypted to 1 key(s): {backup.fingerprint(public_b)}." in msg and f"Not used: {fp}" in msg
    newest = max(usb.iterdir(), key=lambda p: p.stat().st_mtime_ns)
    assert backup.decrypt_listing(newest, secret_b)
    with pytest.raises(pyrage.DecryptError):
        backup.decrypt_listing(newest, secret_a)
    assert backup.read_shared(cfg_b)["recipients"] == [public_b, public_a]  # nothing dropped

    assert "Confirmed" in backup.confirm_shared_key(ctx_b, fp)
    assert "already uses" in backup.confirm_shared_key(ctx_b, fp)  # a reload changes nothing
    cfg_b = ctx_b.load()
    assert cfg_b.backup_recipients == [public_b, public_a] and backup.unconfirmed_recipients(cfg_b) == []
    assert "Not used" not in run_backup(ctx_b, cfg_b, usb)
    newest = max(usb.iterdir(), key=lambda p: p.stat().st_mtime_ns)
    assert backup.decrypt_listing(newest, secret_a) and backup.decrypt_listing(newest, secret_b)
    with pytest.raises(backup.UserError, match="nothing was changed"):
        backup.confirm_shared_key(ctx_b, backup.fingerprint(_key()[1]))


def test_the_cards_offer_a_shared_key_and_the_page_confirms_it(fx, machine_a, usb, tmp_path):
    from diagnoser.cli import build_parser

    ctx_a, cfg_a, _secret, public = machine_a
    ctx_b, _cfg_b = _second_machine(fx, tmp_path)
    run_backup(ctx_a, cfg_a, usb)
    fp = backup.fingerprint(public)
    client, post = _client(ctx_b)
    home, setup = client.get("/").text, client.get("/setup").text
    assert fp in home and 'href="/setup#backup"' in home and "No backup key set yet" not in home
    assert f'id="backup-confirm-{fp}"' in setup and "Confirm a key" in setup and "no backup key on this machine" not in setup
    assert public not in home + setup

    r = client.post("/setup/backup/confirm-key", data={"fingerprint": "nope"}, headers=post)
    assert r.status_code == 422 and ctx_b.load().backup_recipients == []
    r = client.post("/setup/backup/confirm-key", data={"fingerprint": fp}, headers=post)
    assert r.status_code == 200 and "Confirmed." in r.text and f'id="backup-confirm-{fp}"' not in r.text
    assert ctx_b.load().backup_recipients == [public]
    assert fp not in client.get("/").text
    r = client.get("/setup/backup/confirm-key")
    assert (r.status_code, r.headers["location"]) == (303, "/setup#backup")
    assert "confirm-key" not in build_parser().format_help()


def test_a_key_confirmed_while_new_key_waits_for_the_paste_is_kept(fx, machine_a, usb, tmp_path):
    ctx_a, cfg_a, _secret, public = machine_a
    ctx_b, _cfg_b = _second_machine(fx, tmp_path)
    run_backup(ctx_a, cfg_a, usb)

    class Tty:
        def isatty(self):
            return True

    shown = []

    def paste(_label):
        backup.confirm_shared_key(ctx_b, backup.fingerprint(public))  # the owner presses the button meanwhile
        return shown[0].split("    ")[1].split("\n")[0]

    backup.new_key(ctx_b, stdin=Tty(), say=shown.append, prompt=paste, add=True)
    assert len(ctx_b.load().backup_recipients) == 2 and public in ctx_b.load().backup_recipients


def test_adding_a_key_on_machine_b_never_takes_up_the_shared_one(fx, machine_a, usb, tmp_path):
    ctx_a, cfg_a, _secret, public = machine_a
    ctx_b, _cfg_b = _second_machine(fx, tmp_path)
    run_backup(ctx_a, cfg_a, usb)

    class Tty:
        def isatty(self):
            return True

    shown = []
    backup.new_key(ctx_b, stdin=Tty(), say=shown.append, prompt=lambda _p: shown[0].split("    ")[1].split("\n")[0], add=True)
    own = ctx_b.load().backup_recipients
    assert len(own) == 1 and public not in own
    assert backup.read_shared(ctx_b.load())["recipients"] == [own[0], public]


def test_machine_b_encrypts_to_the_shared_key_and_adds_its_own(fx, machine_a, usb, tmp_path):
    ctx_a, cfg_a, secret_a, public_a = machine_a
    ctx_b, cfg_b = _second_machine(fx, tmp_path)
    run_backup(ctx_a, cfg_a, usb)

    backup.confirm_shared_key(ctx_b, backup.fingerprint(public_a))
    cfg_b = ctx_b.load()
    run_backup(ctx_b, cfg_b, usb)
    newest = max(usb.iterdir(), key=lambda p: p.stat().st_mtime_ns)
    assert "laptop" in newest.name
    assert backup.decrypt_listing(newest, secret_a)

    # B adds a key of its own: both machines then encrypt to both.
    secret_b, public_b = _key()
    cfg_b.backup_recipients = [public_b, public_a]
    ctx_b.save(cfg_b)
    run_backup(ctx_b, cfg_b, usb)
    assert backup.known_recipients(cfg_a) == [public_a, public_b]  # A's machine.toml never changed
    assert json.loads((fx.data_root / "private" / SHARED_FILE).read_text(encoding="utf-8"))["recipients"] == [public_b, public_a]
    newest = max(usb.iterdir(), key=lambda p: p.stat().st_mtime_ns)
    assert backup.decrypt_listing(newest, secret_a) and backup.decrypt_listing(newest, secret_b)


def test_a_key_only_in_machine_toml_stays_in_use_and_is_published(fx, machine_a, usb):
    ctx, cfg, _secret, public = machine_a
    _s2, other = _key()
    _write_shared(fx, format=1, recipients=[other])
    assert backup.effective_recipients(cfg) == [public]
    assert backup.known_recipients(cfg) == [public, other]  # machine.toml's first, then the shared file's extras
    run_backup(ctx, cfg, usb)
    assert json.loads((fx.data_root / "private" / SHARED_FILE).read_text(encoding="utf-8"))["recipients"] == [public, other]
    assert ctx.load().backup_recipients == [public]  # machine.toml is never rewritten by a backup


def test_new_key_publishes_its_public_half_and_keeps_the_last_backup(fx, machine_a, usb):
    ctx, cfg, _secret, public = machine_a
    run_backup(ctx, cfg, usb)
    before = backup.last_status(ctx)

    class Tty:
        def isatty(self):
            return True

    shown = []
    backup.new_key(ctx, stdin=Tty(), say=shown.append, prompt=lambda _p: shown[0].split("    ")[1].split("\n")[0], add=True)
    data = json.loads((fx.data_root / "private" / SHARED_FILE).read_text(encoding="utf-8"))
    assert len(data["recipients"]) == 2 and data["recipients"][0] == public
    assert "AGE-SECRET-KEY" not in json.dumps(data)
    assert backup.last_status(ctx)["last_backup_at"] == before["last_backup_at"]


def test_a_second_machine_is_told_a_key_exists_instead_of_making_another(fx, machine_a, usb, tmp_path):
    ctx_a, cfg_a, *_ = machine_a
    run_backup(ctx_a, cfg_a, usb)
    ctx_b, _cfg_b = _second_machine(fx, tmp_path)

    class Tty:
        def isatty(self):
            return True

    with pytest.raises(backup.UserError, match="already saved"):
        backup.new_key(ctx_b, stdin=Tty(), say=lambda _t: None, prompt=lambda _p: "")


def test_the_old_per_machine_status_still_works(fx, machine_a):
    ctx, cfg, _secret, _public = machine_a
    assert not (fx.data_root / "private" / SHARED_FILE).exists()
    status = backup.record_backup_status(ctx, cfg, 7, 1234)  # what an older version left behind
    got = backup.last_status(ctx)
    assert got["source"] == "machine" and got["files"] == 7 and got["last_backup_at"] == status["last_backup_at"]
    assert backup.effective_recipients(cfg) == cfg.backup_recipients
    assert check_layout(fx.data_root).ok


def test_the_newer_record_wins_whichever_file_holds_it(fx, machine_a):
    ctx, cfg, *_ = machine_a
    backup.record_backup_status(ctx, cfg, 7, 1234)
    old = date.today() - timedelta(days=10)
    _write_shared(fx, format=1, recipients=[], last_backup_at=f"{old.isoformat()}T10:00:00Z",
                  last_backup_date=old.isoformat(), machine="laptop", files=3, size_bytes=1)
    assert backup.last_status(ctx)["files"] == 7  # this machine's own is newer
    new = date.today() + timedelta(days=1)
    _write_shared(fx, format=1, recipients=[], last_backup_at=f"{new.isoformat()}T10:00:00Z",
                  last_backup_date=new.isoformat(), machine="laptop", files=3, size_bytes=1)
    assert backup.last_status(ctx)["files"] == 3
    assert backup.backup_age_days(backup.last_status(ctx)) == 0  # a clock ahead of ours is never "-1 days"


@pytest.mark.parametrize("payload", ["{broken", "[]", '{"recipients": "age1x", "last_backup_date": 5}',
                                      '{"recipients": ["AGE-SECRET-KEY-1ABC", 3, "age1notakey"], "files": -1}'])
def test_a_damaged_shared_file_reads_as_empty_and_never_adds_a_key(fx, machine_a, payload):
    ctx, cfg, _secret, public = machine_a
    (fx.data_root / "private" / SHARED_FILE).write_text(payload, encoding="utf-8")
    assert backup.last_status(ctx) is None
    assert backup.effective_recipients(cfg) == [public]


def test_a_failed_shared_write_does_not_fail_the_backup(fx, machine_a, usb, monkeypatch):
    ctx, cfg, *_ = machine_a
    real = backup.atomic_write_text

    def refuse(path, text):
        if path.name == SHARED_FILE:
            raise PermissionError("read-only")
        real(path, text)

    monkeypatch.setattr(backup, "atomic_write_text", refuse)
    msg = run_backup(ctx, cfg, usb)
    assert "Warning: the shared backup record" in msg and len(list(usb.iterdir())) == 1
    assert backup.last_status(ctx)["source"] == "machine"  # the per-machine record still holds it


@pytest.mark.plants_files
def test_a_drive_conflict_copy_of_the_shared_file_warns_with_advice(fx, machine_a):
    (fx.data_root / "private" / "backup_state (1).json").write_text("{}", encoding="utf-8")
    (fx.data_root / "private" / "inventory (1).json").write_text("{}", encoding="utf-8")
    rep = check_layout(fx.data_root)
    assert rep.unexpected == ["private/inventory (1).json"]  # any other conflict copy in private/ still fails
    assert len(rep.warnings) == 1 and rep.warnings[0].startswith("private/backup_state (1).json (a copy Google Drive made")
    assert "safe to delete" in rep.warnings[0]
    # and the copy is never read as the record
    assert backup.read_shared(fx.ctx.load())["status"] is None


def test_a_conflict_copy_does_not_stop_a_backup(fx, machine_a, usb):
    ctx, cfg, *_ = machine_a
    (fx.data_root / "private" / "backup_state (1).json").write_text("{}", encoding="utf-8")
    run_backup(ctx, cfg, usb)
    assert (fx.data_root / "private" / "backup_state (1).json").exists()  # never deleted for the owner


def test_the_setup_page_on_machine_b_accepts_the_shared_key(fx, machine_a, usb, tmp_path):
    from diagnoser.serve.page_base import ServeState

    ctx_a, cfg_a, *_ = machine_a
    ctx_b, cfg_b = _second_machine(fx, tmp_path)
    state_b = ServeState(ctx=ctx_b, port=54399, mode="real")
    badge = lambda: setup_page.page_model(state_b)["section_badges"]["backup"]["label"]  # noqa: E731
    assert "key not set" in badge()
    with pytest.raises(backup.UserError, match="No backup key yet"):
        setup_actions.validate_backup_dest(ctx_b, cfg_b, str(usb))

    run_backup(ctx_a, cfg_a, usb)

    assert badge() == "Confirm a key"
    with pytest.raises(backup.UserError, match="haven't confirmed"):
        setup_actions.validate_backup_dest(ctx_b, cfg_b, str(usb))
    backup.confirm_shared_key(ctx_b, backup.fingerprint(backup.unconfirmed_recipients(cfg_b)[0]))
    assert setup_actions.validate_backup_dest(ctx_b, ctx_b.load(), str(usb)) == usb  # the page's backup path accepts it
    assert "Last backed up" in badge()


def test_the_setup_badge_says_ready_with_a_confirmed_key_and_no_backup_yet(fx, tmp_path):
    from diagnoser.serve.page_base import ServeState

    ctx_b, _cfg_b = _second_machine(fx, tmp_path)
    _s, public = _key()
    _write_shared(fx, format=1, recipients=[public])
    backup.confirm_shared_key(ctx_b, backup.fingerprint(public))
    label = setup_page.page_model(ServeState(ctx=ctx_b, port=54399, mode="real"))["section_badges"]["backup"]["label"]
    assert label == "Ready (optional)"


def test_the_setup_banner_on_machine_b_follows_the_shared_key(fx, tmp_path):
    from fastapi.testclient import TestClient

    from diagnoser.serve.app import create_app
    from diagnoser.serve.page_base import ServeState

    ctx_b, _cfg_b = _second_machine(fx, tmp_path)
    origin = "http://127.0.0.1:54398"
    state = ServeState(ctx=ctx_b, port=54398, mode="real")
    client = TestClient(create_app(state), base_url=origin, follow_redirects=False)
    assert client.get("/_auth", params={"t": state.new_token()}).status_code == 302
    banner = "no backup key on this machine yet"

    assert banner in client.get("/setup").text  # no key anywhere
    _s, public = _key()
    _write_shared(fx, format=1, recipients=[public])
    assert banner not in client.get("/setup").text  # the shared key is offered instead


@pytest.mark.parametrize("machine", ["Dr. Quillon's laptop", "x" * 40, "UPPER", ""])
def test_a_free_text_machine_value_in_the_shared_file_is_blanked(fx, machine_a, machine):
    ctx, *_ = machine_a
    when = date.today().isoformat()
    _write_shared(fx, format=1, recipients=[], last_backup_at=f"{when}T10:00:00Z", last_backup_date=when,
                  machine=machine, files=1, size_bytes=1)
    got = backup.last_status(ctx)
    assert got is not None and got["machine"] == ""
    assert machine not in str(_backup_check(ctx).detail) or machine == ""


def test_a_real_machine_id_is_kept(fx, machine_a):
    ctx, *_ = machine_a
    when = date.today().isoformat()
    _write_shared(fx, format=1, recipients=[], last_backup_at=f"{when}T10:00:00Z", last_backup_date=when,
                  machine="laptop-2", files=1, size_bytes=1)
    assert backup.last_status(ctx)["machine"] == "laptop-2"


def test_the_order_is_by_utc_time_not_by_the_writers_local_date(fx, machine_a):
    ctx, cfg, *_ = machine_a
    today = date.today()
    # Machine's own record: 23:30 UTC on `today`, filed under the local date `today + 1` (a zone ahead of UTC).
    own = {"last_backup_at": f"{today.isoformat()}T23:30:00Z", "last_backup_date": (today + timedelta(days=1)).isoformat(),
           "machine": cfg.machine_id, "files": 1, "size_bytes": 1}
    (ctx.local / STATUS_FILE).parent.mkdir(parents=True, exist_ok=True)
    (ctx.local / STATUS_FILE).write_text(json.dumps(own), encoding="utf-8")
    # Shared record: 01:00 UTC next day, filed under the local date `today` (a zone behind UTC): the later instant.
    later = today + timedelta(days=1)
    _write_shared(fx, format=1, recipients=[], last_backup_at=f"{later.isoformat()}T01:00:00Z",
                  last_backup_date=today.isoformat(), machine="laptop", files=2, size_bytes=1)
    assert backup.last_status(ctx)["files"] == 2


# ---- doctor ------------------------------------------------------------------


def _backup_check(ctx):
    checks, _log = doctor.run_doctor(ctx)
    return next(c for c in checks if c.title == "Backup")


def test_doctor_warns_when_no_backup_is_recorded(fx):
    c = _backup_check(fx.ctx)
    assert c.status == "warn" and "no backup recorded" in c.detail and "--new-key" in c.detail


def test_doctor_reports_the_age_from_the_shared_record_on_the_other_machine(fx, machine_a, usb, tmp_path):
    ctx_a, cfg_a, *_ = machine_a
    run_backup(ctx_a, cfg_a, usb)
    ctx_b, _cfg_b = _second_machine(fx, tmp_path)
    c = _backup_check(ctx_b)
    assert c.status == "warn"  # B's next backup would refuse
    assert c.detail.startswith("last backup 0 day(s) ago (machine 'desktop'") and "shared record" in c.detail
    assert "0 key(s) in use, 1 more only in the shared file: confirm it on Setup" in c.detail
    assert str(usb) not in c.detail and str(fx.data_root) not in c.detail


@pytest.mark.parametrize("age,status", [(30, "ok"), (31, "warn")])
def test_doctor_warns_past_the_threshold(fx, machine_a, age, status):
    _ctx, _cfg, _secret, public = machine_a
    when = date.today() - timedelta(days=age)
    _write_shared(fx, format=1, recipients=[public], last_backup_at=f"{when.isoformat()}T12:00:00Z",
                  last_backup_date=when.isoformat(), machine="laptop", files=9, size_bytes=5)
    c = _backup_check(fx.ctx)
    assert c.status == status and f"{age} day(s) ago" in c.detail
    assert (f"older than {backup.STALE_DAYS} days" in c.detail) == (status == "warn")


def test_doctor_reads_the_old_per_machine_status(fx, machine_a):
    ctx, cfg, *_ = machine_a
    backup.record_backup_status(ctx, cfg, 7, 1234)
    c = _backup_check(ctx)
    assert c.status == "ok" and "this machine's own record" in c.detail and "7 file(s)" in c.detail


def test_doctor_warns_about_a_conflict_copy_through_allowed_names(fx, machine_a):
    (fx.data_root / "private" / "backup_state (2).json").write_text("{}", encoding="utf-8")
    checks, _log = doctor.run_doctor(fx.ctx)
    names = next(c for c in checks if c.title == "Allowed names")
    assert names.status == "warn"
