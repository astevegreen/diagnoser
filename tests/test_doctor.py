"""`diagnoser doctor` (PLAN §6 M0, §7 Drive)."""

import subprocess

import pytest

from diagnoser import doctor, keystore
from diagnoser.doctor import format_report, run_doctor


@pytest.fixture(autouse=True)
def no_keyring(monkeypatch):
    monkeypatch.setattr(keystore, "has_gemini_key", lambda: False)


def _by_title(checks):
    return {c.title: c for c in checks}


def test_doctor_on_the_fixtures(fx):
    checks, log = run_doctor(fx.ctx)
    c = _by_title(checks)
    assert c["Machine config"].status == "ok"
    assert c["Disk encryption"].status == "warn"  # desktop, BitLocker off
    assert c["Agent data settings"].status == "warn"
    assert c["Allowed names"].status == "ok"
    assert c["Folder containment"].status == "ok"
    assert c["Drive: data root"].detail == "mirror"
    assert c["Drive: raw root pb1"].detail.startswith("streams")
    assert c["Claude Code rules"].status == "fail"  # not applied yet
    assert (fx.ctx.logs_dir / log).is_file()
    text, code = format_report(checks, log)
    assert "Manual checklist" in text and code == 1


def test_portable_machine_fails_on_bitlocker(portable_fx):
    c = _by_title(run_doctor(portable_fx.ctx)[0])
    assert c["Disk encryption"].status == "fail"


def test_a_managed_folder_inside_a_raw_root_fails(fx):
    cfg = fx.ctx.load()
    cfg.raw_roots["big"] = fx.ctx.home / "My Drive"  # a raw root that contains the data root
    fx.ctx.save(cfg)
    c = _by_title(run_doctor(fx.ctx)[0])
    assert c["Folder containment"].status == "fail"
    assert "raw root big" in c["Folder containment"].detail


def test_inventory_excludes_are_checked(fx):
    assert "Inventory excludes" not in _by_title(run_doctor(fx.ctx)[0])
    cfg = fx.ctx.load()
    cfg.exclude = [fx.files["nfd"].parent]
    fx.ctx.save(cfg)
    c = _by_title(run_doctor(fx.ctx)[0])["Inventory excludes"]
    assert (c.status, c.detail) == ("ok", "1 path(s), skipped by the inventory and backup")
    cfg.exclude += [fx.base / "elsewhere", fx.cfg.raw_roots["pa1"] / "gone"]
    fx.ctx.save(cfg)
    c = _by_title(run_doctor(fx.ctx)[0])["Inventory excludes"]
    assert c.status == "warn"
    assert c.detail == "3 path(s): 1 outside every raw root and the Genome reports, so they do nothing; 2 not on this machine"


@pytest.mark.plants_files
def test_bad_names_fail_with_counts_only(fx):
    (fx.data_root / "private" / "identities (1).json").write_text("{}", encoding="utf-8")
    checks, log = run_doctor(fx.ctx)
    c = _by_title(checks)
    assert c["Allowed names"].status == "fail"
    assert "identities" not in c["Allowed names"].detail
    assert "identities (1).json" in (fx.ctx.logs_dir / log).read_text(encoding="utf-8")


def test_data_in_git_is_reported(fx):
    repo = fx.ctx.repo
    def git(*a):
        return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *a], check=True, capture_output=True)
    git("init", "-q")
    (repo / "labs.pdf").write_bytes(b"%PDF")
    git("add", "labs.pdf")
    git("commit", "-qm", "oops", "--no-verify")
    c = _by_title(run_doctor(fx.ctx)[0])
    assert c["Data in git"].status == "fail" and c["Data in git"].detail.startswith("1 tracked")
    git("rm", "-q", "--cached", "labs.pdf")
    git("commit", "-qm", "remove", "--no-verify")
    c = _by_title(run_doctor(fx.ctx)[0])
    assert c["Data in git"].status == "fail" and "1 more in history" in c["Data in git"].detail


def test_applied_rules_pass(fx, run):
    run(fx.ctx, "guard", "--apply", "--apply-global")
    c = _by_title(run_doctor(fx.ctx)[0])
    assert c["Claude Code rules"].status == "ok"
    assert c["Antigravity workspace hook"].status == "ok"
    assert c["Antigravity global hook"].status == "ok"
    assert c["Antigravity CLI rules"].status == "ok"
    assert c["Claude Code global hook"].status == "ok"
    assert c["Global hook file"].status == "ok"


def test_online_only_files_are_counted(fx, monkeypatch):
    import os

    from diagnoser import winsys

    real_stat = os.stat

    class FakeStat:
        def __init__(self, st):
            self._st = st
            self.st_file_attributes = winsys.FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS

        def __getattr__(self, name):
            return getattr(self._st, name)

    monkeypatch.setattr(doctor.os, "stat", lambda p, **kw: FakeStat(real_stat(p, **kw)))
    assert doctor.online_only_count(fx.cfg.raw_roots["pb1"]) == 1


def test_doctor_identities_matches_agent_scrub_on_profiles_toml(fx):
    toml = fx.data_root / "private" / "profiles.toml"
    toml.write_text("", encoding="utf-8")
    c = doctor._check_identities(fx.data_root)
    assert c.status == "fail" and "profiles.toml" in c.detail
    toml.write_text('[profiles.pa]\ndisplay_name = "Owner"\n', encoding="utf-8")
    c2 = doctor._check_identities(fx.data_root)
    assert c2.status == "fail" and "profiles.toml" in c2.detail


def _containment(fx, token, path):
    cfg = fx.ctx.load()
    cfg.raw_roots[token] = path
    fx.ctx.save(cfg)
    return _by_title(run_doctor(fx.ctx)[0])["Folder containment"]


def test_a_raw_root_inside_the_data_root_fails(fx):
    # Guards: the `is_within(raw, root)` line of the containment check.
    c = _containment(fx, "inner", fx.data_root / "inbox" / "stray")
    assert c.status == "fail" and "raw root inner is inside the data root" in c.detail


def test_the_app_data_folder_inside_a_raw_root_fails(fx):
    # Guards: the `is_within(ctx.app_data, raw)` line.
    c = _containment(fx, "wide", fx.ctx.app_data.parent)
    assert c.status == "fail" and "the app-data folder is inside raw root wide" in c.detail


def test_the_repo_inside_a_raw_root_fails(fx):
    # Guards: the `is_within(ctx.repo, raw)` line.
    c = _containment(fx, "wide", fx.ctx.repo.parent)
    assert c.status == "fail" and "the repo is inside raw root wide" in c.detail


def test_the_data_root_inside_the_repo_fails(fx):
    # Guards: the `is_within(root, ctx.repo)` line.
    cfg = fx.ctx.load()
    cfg.data_root = fx.ctx.repo / "data"
    cfg.data_root.mkdir(parents=True, exist_ok=True)
    fx.ctx.save(cfg)
    c = _by_title(run_doctor(fx.ctx)[0])["Folder containment"]
    assert c.status == "fail" and "the data root is inside the repo" in c.detail


def test_doctor_warns_for_each_profile_without_a_birth_date(fx):
    toml = fx.data_root / "private" / "profiles.toml"
    c = _by_title(run_doctor(fx.ctx)[0])["Birth dates"]
    assert c.status == "warn"
    assert "profile pa, pb" in c.detail and "unmasked" in c.detail
    # Tokens only: no display name reaches the line.
    for line in toml.read_text(encoding="utf-8").splitlines():
        if line.startswith("display_name"):
            assert line.split('"')[1] not in c.detail

    toml.write_text(toml.read_text(encoding="utf-8").replace("[profiles.pa]\n", "[profiles.pa]\nbirth_date = 1979-04-17\n", 1), encoding="utf-8")
    c = _by_title(run_doctor(fx.ctx)[0])["Birth dates"]
    assert c.status == "warn" and c.detail.startswith("no birth date for profile pb;")

    toml.write_text(toml.read_text(encoding="utf-8").replace("[profiles.pb]\n", "[profiles.pb]\nbirth_date = 1981-09-03\n", 1), encoding="utf-8")
    c = _by_title(run_doctor(fx.ctx)[0])["Birth dates"]
    assert c.status == "ok" and "2 profile(s)" in c.detail


def test_birth_date_warning_goes_through_redact(fx, monkeypatch):
    monkeypatch.setattr("diagnoser.errors.redact", lambda text, labels=None: "REDACTED")
    assert doctor._check_birth_dates(fx.data_root).detail == "REDACTED"


def test_a_backup_holding_a_file_that_wasnt_imported_warns_with_a_count_only(fx):
    from diagnoser import backup

    cfg = fx.ctx.load()
    backup.record_backup_status(fx.ctx, cfg, 5, 100)
    assert "imported" not in _by_title(run_doctor(fx.ctx)[0])["Backup"].detail
    backup.record_backup_status(fx.ctx, cfg, 5, 100, left=[{"name": "Quillon.json", "why": "x"}])
    c = _by_title(run_doctor(fx.ctx)[0])["Backup"]
    assert c.status == "warn" and "1 file(s) in it couldn't be imported" in c.detail and "Quillon" not in c.detail
