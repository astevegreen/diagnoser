"""`diagnoser restore` and `backup --check` (SAF-1): a backup is proven by opening it, on synthetic data in tmp_path."""

import hashlib
import io
import json
import os
import tarfile
from pathlib import Path

import pytest

from diagnoser import backup
from diagnoser.backup import check_archive, run_backup, run_restore
from diagnoser.config import Context
from diagnoser.errors import UserError
from diagnoser.layout import MANAGED, check_layout
from diagnoser.rebuild import dump_hash, run_rebuild


@pytest.fixture
def made(fx, tmp_path):
    """The fixtures, keyed and backed up once: (fixture, config, secret, archive)."""
    import pyrage

    ident = pyrage.x25519.Identity.generate()
    cfg = fx.ctx.load()
    cfg.backup_recipients = [str(ident.to_public())]
    fx.ctx.save(cfg)
    dest = tmp_path / "usb"
    dest.mkdir()
    run_backup(fx.ctx, cfg, dest)
    (archive,) = dest.iterdir()
    return fx, cfg, str(ident), archive


def _new_machine(tmp_path, name="new") -> Context:
    return Context(repo=tmp_path / name / "repo", app_data=tmp_path / name / "appdata", home=tmp_path / name / "home")


def _snapshot(base: Path) -> dict[str, tuple[int, int, str]]:
    out = {}
    for dirpath, dirs, files in os.walk(base):
        for d in dirs:
            out[(Path(dirpath) / d).relative_to(base).as_posix() + "/"] = (0, 0, "")
        for f in files:
            p = Path(dirpath) / f
            st = p.stat()
            out[p.relative_to(base).as_posix()] = (st.st_size, st.st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
    return out


def test_a_restored_root_rebuilds_to_the_same_database(made, tmp_path):
    fx, cfg, secret, archive = made
    run_rebuild(fx.ctx, cfg)
    original = dump_hash(fx.ctx.cache_db)

    ctx = _new_machine(tmp_path)
    root, raw_to = tmp_path / "new" / "Diagnoser", tmp_path / "new" / "Medical"
    msg, ok = run_restore(ctx, archive, root, secret, raw_to=raw_to)
    assert ok, msg
    for folder in MANAGED:  # the ones the archive leaves out too: refcache/, locks/, ...
        assert (root / folder).is_dir(), folder
    assert check_layout(root).ok
    new_cfg = ctx.load()
    assert new_cfg.data_root == root  # machine.toml written, as `init` does
    assert new_cfg.backup_recipients == cfg.backup_recipients  # the key that opened it backs the next one up
    # each token points at the folder it was restored to: machine.toml is new, so nothing there was the owner's choice
    assert new_cfg.raw_roots == {t: raw_to / t for t in cfg.raw_roots}
    assert "Set [raw_roots]" in msg and "by hand" not in msg
    run_rebuild(ctx, new_cfg)
    assert dump_hash(ctx.cache_db) == original
    for token, old in cfg.raw_roots.items():
        for p in old.rglob("*"):
            if p.is_file() and not p.name.startswith("._") and p.name not in (".DS_Store", "desktop.ini", "Thumbs.db"):
                assert (raw_to / token / p.relative_to(old)).read_bytes() == p.read_bytes()
    assert "Restored" in msg and str(tmp_path) not in msg and "Testperson" not in msg


def test_backup_check_opens_the_archive_and_writes_nothing(made, tmp_path, run, monkeypatch):
    import getpass

    from conftest import FakeTTY

    fx, _cfg, secret, archive = made
    before = _snapshot(tmp_path)
    monkeypatch.setattr("sys.stdin", FakeTTY())
    monkeypatch.setattr(getpass, "getpass", lambda _label: secret)
    code, out, err = run(fx.ctx, "backup", "--check", str(archive))
    assert code == 0, err
    assert "opens with this key" in out and "every one matches the manifest" in out and "Nothing was written" in out
    assert str(tmp_path) not in out + err
    assert _snapshot(tmp_path) == before  # no file created, changed or removed, anywhere in the test's folders


def test_check_refuses_another_key_and_a_damaged_archive(made, tmp_path):
    import pyrage

    _fx, _cfg, secret, archive = made
    with pytest.raises(UserError, match="doesn't open it"):
        check_archive(archive, str(pyrage.x25519.Identity.generate()))
    cut = tmp_path / "cut.tar.age"
    cut.write_bytes(archive.read_bytes()[:-100])
    with pytest.raises(UserError, match="damaged or incomplete"):
        check_archive(cut, secret)
    with pytest.raises(UserError, match="age secret key"):
        check_archive(archive, "not a key")


def _archive_of(tmp_path, members: dict[str, bytes], manifest_files=None) -> tuple[Path, str]:
    import pyrage

    ident = pyrage.x25519.Identity.generate()
    files = manifest_files
    if files is None:
        files = [{"name": n, "size": len(b), "sha256": hashlib.sha256(b).hexdigest()} for n, b in members.items()]

    def produce(out):
        with tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT) as tar:
            for name, data in members.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            m = json.dumps({"format": 1, "created": "2026-01-02", "machine": "desktop", "files": files}).encode()
            info = tarfile.TarInfo("manifest.json")
            info.size = len(m)
            tar.addfile(info, io.BytesIO(m))

    target = tmp_path / "made.tar.age"
    backup.encrypt_stream(produce, target, [ident.to_public()])
    return target, str(ident)


def test_a_file_that_differs_from_the_manifest_refuses(tmp_path):
    archive, secret = _archive_of(
        tmp_path, {"data/events/a.jsonl": b"{}\n"}, manifest_files=[{"name": "data/events/a.jsonl", "size": 3, "sha256": "0" * 64}]
    )
    with pytest.raises(UserError, match="don't match its manifest"):
        check_archive(archive, secret)
    root = tmp_path / "root"
    with pytest.raises(UserError, match="don't match its manifest"):
        run_restore(_new_machine(tmp_path), archive, root, secret)
    assert not root.exists()


@pytest.mark.parametrize("name", [
    "data/private/../../evil.txt", "data/notafolder/x.json", "elsewhere/x.json", "raw/R1/x.pdf",
    "raw/r1\n/x.pdf",  # a token that only `match` (whose $ allows a final newline) would take
    "data/private/CON", "data/private/nul.txt", "data/events/Com1.jsonl", "raw/r1/LPT9.pdf", "raw/r1/aux.tar.gz",
    "data/private/x.", "data/private/x ", "raw/r1/folder./x.pdf",
])
def test_a_member_outside_data_and_raw_refuses(tmp_path, name):
    archive, secret = _archive_of(tmp_path, {name: b"x"})
    root = tmp_path / "root"
    with pytest.raises(UserError, match="isn't a Diagnoser backup"):
        run_restore(_new_machine(tmp_path), archive, root, secret, skip_raw=True)
    assert not root.exists() and not (tmp_path / "evil.txt").exists()


def test_names_that_differ_only_by_case_refuse(tmp_path):
    archive, secret = _archive_of(tmp_path, {"data/events/a.jsonl": b"1\n", "data/events/A.jsonl": b"2\n"})
    with pytest.raises(UserError, match="one file twice"):
        check_archive(archive, secret)


def _tmp_files(base: Path) -> list[Path]:
    return [p for p in base.rglob("*.tmp")]


def _files(base: Path) -> list[Path]:
    return [p for p in base.rglob("*") if p.is_file()] if base.exists() else []


def test_a_write_that_fails_in_the_second_pass_leaves_nothing(made, tmp_path, monkeypatch):
    _fx, _cfg, secret, archive = made
    real = backup._read_archive
    calls = []

    def second_pass_fails(archive, identity, sink=None, tick=None):
        calls.append(sink)
        if sink is None:
            return real(archive, identity)
        opened = []

        def failing_sink(name, info):
            out = sink(name, info)
            if out is not None:
                opened.append(out)
                if len(opened) == 3:
                    def boom(_data):
                        raise OSError("disk full")

                    out.write = boom
            return out

        return real(archive, identity, failing_sink)

    monkeypatch.setattr(backup, "_read_archive", second_pass_fails)
    root, raw_to = tmp_path / "new" / "Diagnoser", tmp_path / "new" / "Medical"
    with pytest.raises(UserError, match="couldn't be written"):
        run_restore(_new_machine(tmp_path), archive, root, secret, raw_to=raw_to)
    assert len(calls) == 2
    assert not (tmp_path / "new").exists()  # not even an empty folder


def test_a_failed_restore_keeps_the_folders_that_were_there(made, tmp_path, monkeypatch):
    _fx, _cfg, secret, archive = made
    root, raw_to = tmp_path / "new" / "Diagnoser", tmp_path / "new" / "Medical"
    (root / "events").mkdir(parents=True)  # the owner's own empty folder
    raw_to.mkdir()
    before = _snapshot(tmp_path / "new")

    def no_move(a, b):
        raise PermissionError("in use")

    monkeypatch.setattr(os, "replace", no_move)
    with pytest.raises(UserError, match="Nothing was restored") as caught:
        run_restore(_new_machine(tmp_path, "m"), archive, root, secret, raw_to=raw_to)
    assert str(tmp_path) not in str(caught.value)
    assert _snapshot(tmp_path / "new") == before


def test_ctrl_c_while_writing_leaves_the_target_as_it_was(made, tmp_path, monkeypatch):
    _fx, _cfg, secret, archive = made
    real, calls = backup.tmp_name, []

    def stop(dest):
        calls.append(dest)
        if len(calls) == 4:
            raise KeyboardInterrupt
        return real(dest)

    monkeypatch.setattr(backup, "tmp_name", stop)
    with pytest.raises(UserError, match="was stopped. Nothing was restored"):
        run_restore(_new_machine(tmp_path, "m"), archive, tmp_path / "new" / "Diagnoser", secret, skip_raw=True)
    assert not (tmp_path / "new").exists()


def test_a_temporary_file_that_cant_be_removed_is_counted(made, tmp_path, monkeypatch):
    _fx, _cfg, secret, archive = made
    real_unlink, kept = Path.unlink, []

    def unlink(self, missing_ok=False):
        if self.name.endswith(".tmp") and not kept:
            kept.append(self)
            raise PermissionError("in use")
        return real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(os, "replace", lambda a, b: (_ for _ in ()).throw(OSError("gone")))
    monkeypatch.setattr(Path, "unlink", unlink)
    with pytest.raises(UserError, match=r"1 temporary file\(s\) ending in .tmp couldn't be removed") as caught:
        run_restore(_new_machine(tmp_path, "m"), archive, tmp_path / "new" / "Diagnoser", secret, skip_raw=True)
    assert _files(tmp_path / "new") == kept and kept[0].name not in str(caught.value)


def test_a_setup_step_that_fails_after_the_files_are_in_says_not_to_restore_again(made, tmp_path, monkeypatch):
    _fx, _cfg, secret, archive = made

    def full(self, cfg):
        raise OSError("disk full")

    monkeypatch.setattr(Context, "save", full)
    root = tmp_path / "new" / "Diagnoser"
    with pytest.raises(UserError, match="were restored and match the manifest.*Don't restore again"):
        run_restore(_new_machine(tmp_path, "m"), archive, root, secret, skip_raw=True)
    assert _files(root) and _tmp_files(root) == []


def test_raw_roots_already_in_machine_toml_are_left_alone(made, tmp_path, no_battery):
    from diagnoser.datainit import init_root

    _fx, _cfg, secret, archive = made
    ctx = _new_machine(tmp_path, "m")
    root, raw_to = tmp_path / "new" / "Diagnoser", tmp_path / "new" / "Medical"
    init_root(ctx, root)
    cfg = ctx.load()
    mine = tmp_path / "mine"
    mine.mkdir()
    cfg.raw_roots = {"pa1": mine}
    ctx.save(cfg)
    msg, _ok = run_restore(ctx, archive, root, secret, raw_to=raw_to)
    assert ctx.load().raw_roots == {"pa1": mine} and "Set [raw_roots]" not in msg and "add each raw root" in msg


def test_a_backup_in_the_first_format_still_restores(tmp_path):
    """The archive, the shared record and the key exactly as the code before `fix/backup-restore-edges` wrote them.

    The writer below is a frozen copy of that code (pyrage's one-call encryption, the PAX tar, the format-1 manifest),
    since the repo's guard keeps `.age` files and keys out of git. Don't update it when `backup.py` changes."""
    import pyrage

    ident, other = pyrage.x25519.Identity.generate(), pyrage.x25519.Identity.generate()
    shared = {
        "format": 1, "recipients": [str(ident.to_public()), str(other.to_public())],
        "last_backup_at": "2026-12-12T10:00:00Z", "last_backup_date": "2026-12-12", "machine": "desktop",
        "files": 3, "size_bytes": 900, "manifest_sha256": "0" * 64,
    }
    members = {
        "raw/r1/2025/visit note.md": b"# Synthetic\n",
        "data/private/backup_state.json": (json.dumps(shared, indent=2) + "\n").encode(),
        "data/private/profiles.toml": b'[profiles.pa]\nraw_roots = ["r1"]\n',
    }
    files, plain = [], io.BytesIO()
    with tarfile.open(fileobj=plain, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size, info.mtime = len(data), 1_760_000_000
            tar.addfile(info, io.BytesIO(data))
            files.append({"name": name, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
        m = json.dumps({"format": 1, "created": "2026-12-12", "machine": "desktop", "files": files}, indent=1, ensure_ascii=False).encode()
        info = tarfile.TarInfo("manifest.json")
        info.size = len(m)
        tar.addfile(info, io.BytesIO(m))
    archive = tmp_path / "diagnoser-backup-2026-12-12-desktop.tar.age"
    archive.write_bytes(pyrage.encrypt(plain.getvalue(), [ident.to_public(), other.to_public()]))

    for n, secret in enumerate((str(ident), str(other))):  # both keys the old backup was made with
        assert "opens with this key" in check_archive(archive, secret)
        ctx = _new_machine(tmp_path, f"m{n}")
        root, raw_to = tmp_path / f"m{n}" / "Diagnoser", tmp_path / f"m{n}" / "Medical"
        msg, ok = run_restore(ctx, archive, root, secret, raw_to=raw_to)
        assert ok, msg
        for name, data in members.items():
            kind, rest = name.split("/", 1)
            assert ((root if kind == "data" else raw_to) / rest).read_bytes() == data
        cfg = ctx.load()
        assert cfg.raw_roots == {"r1": raw_to / "r1"} and backup.last_status(ctx)["files"] == 3
        assert sorted(backup.known_recipients(cfg)) == sorted(shared["recipients"])  # neither key is lost


def test_an_old_machine_toml_keeps_its_keys_and_folder():
    """`[backup]` as it was written before `fix/backup-restore-edges`, read and saved again."""
    from diagnoser.config import MachineConfig

    old = 'machine_id = "desktop"\n\n[backup]\nrecipients = ["age1first", "age1second"]\ndestination = \'E:\\Backups\'\n'
    cfg = MachineConfig.from_toml(MachineConfig.from_toml(old).to_toml())
    assert backup.effective_recipients(cfg) == ["age1first", "age1second"] and cfg.backup_destination == Path("E:\\Backups")


def test_a_move_that_fails_partway_says_how_many_moved(made, tmp_path, monkeypatch):
    _fx, _cfg, secret, archive = made
    real, moves = os.replace, []

    def fail_after_one(a, b):
        if str(a).endswith(".tmp"):
            moves.append(b)
            if len(moves) > 1:
                raise OSError("device gone")
        return real(a, b)

    monkeypatch.setattr(os, "replace", fail_after_one)
    root = tmp_path / "new" / "Diagnoser"
    with pytest.raises(UserError) as caught:
        run_restore(_new_machine(tmp_path), archive, root, secret, skip_raw=True)
    msg = str(caught.value)
    assert "1 file(s) were moved and" in msg and "Empty the target folders" in msg and str(tmp_path) not in msg
    assert _tmp_files(tmp_path / "new") == [] and len(_files(root)) == 1


def test_ctrl_c_just_after_the_first_move_still_counts_it(made, tmp_path, monkeypatch):
    _fx, _cfg, secret, archive = made
    real = os.replace

    def move_then_stop(a, b):
        real(a, b)
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "replace", move_then_stop)
    root = tmp_path / "new" / "Diagnoser"
    with pytest.raises(UserError, match=r"1 file\(s\) were moved"):
        run_restore(_new_machine(tmp_path, "m"), archive, root, secret, skip_raw=True)
    assert len(_files(root)) == 1


def test_a_partial_move_into_a_used_folder_never_says_to_empty_it(made, tmp_path, monkeypatch):
    _fx, _cfg, secret, archive = made
    root, raw_to = tmp_path / "new" / "Diagnoser", tmp_path / "new" / "Medical"
    raw_to.mkdir(parents=True)
    (raw_to / "mine.txt").write_text("mine", encoding="utf-8")
    real, moves = os.replace, []

    def fail_after_two(a, b):
        moves.append(b)
        if len(moves) > 2:
            raise OSError("device gone")
        return real(a, b)

    monkeypatch.setattr(os, "replace", fail_after_two)
    with pytest.raises(UserError) as caught:
        run_restore(_new_machine(tmp_path, "m"), archive, root, secret, raw_to=raw_to, into_existing=True)
    msg = str(caught.value)
    assert "2 file(s) were moved (" in msg and "into the --originals-to folder)" in msg and "don't empty them" in msg
    assert (raw_to / "mine.txt").read_text(encoding="utf-8") == "mine" and str(tmp_path) not in msg


def test_a_folder_that_leads_outside_the_target_refuses(made, tmp_path, monkeypatch):
    _fx, _cfg, secret, archive = made
    root = tmp_path / "new" / "Diagnoser"
    outside = tmp_path / "elsewhere"
    real_resolve = Path.resolve

    def resolve(self, strict=False):
        if self == root / "private":  # as if private\ were a junction to another folder
            return outside
        return real_resolve(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    with pytest.raises(UserError, match="leads outside"):
        run_restore(_new_machine(tmp_path), archive, root, secret, skip_raw=True)
    assert _tmp_files(tmp_path / "new") == [] and _files(root) == [] and not outside.exists()


def test_a_saved_key_that_differs_is_kept_and_named(made, tmp_path, no_battery):
    import pyrage

    from diagnoser.datainit import init_root

    _fx, _cfg, secret, archive = made
    ctx = _new_machine(tmp_path)
    root = tmp_path / "new" / "Diagnoser"
    init_root(ctx, root)
    cfg = ctx.load()
    other = str(pyrage.x25519.Identity.generate().to_public())
    cfg.backup_recipients = [other]
    ctx.save(cfg)
    msg, _ok = run_restore(ctx, archive, root, secret, skip_raw=True)
    assert "isn't among the backup keys" in msg and "AGE-SECRET-KEY" not in msg and other not in msg
    assert ctx.load().backup_recipients == [other]


def test_a_key_listed_only_in_the_restored_shared_file_waits_for_the_owner(made, tmp_path, no_battery):
    import pyrage

    from diagnoser.datainit import init_root

    fx, cfg, secret, first = made
    run_backup(fx.ctx, cfg, first.parent)  # this archive holds the shared record, which lists the key
    archive = max(first.parent.iterdir(), key=lambda p: p.stat().st_mtime_ns)
    ctx = _new_machine(tmp_path)
    root = tmp_path / "new" / "Diagnoser"
    init_root(ctx, root)
    new_cfg = ctx.load()
    other = str(pyrage.x25519.Identity.generate().to_public())
    new_cfg.backup_recipients = [other]
    ctx.save(new_cfg)
    msg, _ok = run_restore(ctx, archive, root, secret, skip_raw=True)
    assert "listed only in the shared backup file" in msg and "until you confirm it on Setup" in msg
    assert ctx.load().backup_recipients == [other]  # machine.toml was left as it was
    assert backup.effective_recipients(ctx.load()) == [other]
    assert backup.known_recipients(ctx.load()) == [other, str(pyrage.x25519.Identity.from_str(secret).to_public())]


def test_a_root_that_holds_files_refuses_without_the_flag_and_writes_nothing(made, tmp_path):
    _fx, _cfg, secret, archive = made
    root = tmp_path / "new" / "Diagnoser"
    (root / "notes").mkdir(parents=True)
    (root / "notes" / "mine.txt").write_text("keep", encoding="utf-8")
    before = _snapshot(tmp_path)
    with pytest.raises(UserError, match="already holds 1 file"):
        run_restore(_new_machine(tmp_path), archive, root, secret, raw_to=tmp_path / "new" / "Medical")
    assert _snapshot(tmp_path) == before


def test_an_existing_file_is_never_overwritten_even_with_the_flag(made, tmp_path):
    _fx, _cfg, secret, archive = made
    root = tmp_path / "new" / "Diagnoser"
    (root / "private").mkdir(parents=True)
    mine = root / "private" / "identities.json"
    mine.write_text('{"version": 1, "profiles": {"zz": {}}}\n', encoding="utf-8")
    before = _snapshot(tmp_path)
    with pytest.raises(UserError, match="never overwrites"):
        run_restore(_new_machine(tmp_path), archive, root, secret, skip_raw=True, into_existing=True)
    assert _snapshot(tmp_path) == before


def test_the_flag_restores_next_to_files_the_archive_doesnt_hold(made, tmp_path):
    _fx, _cfg, secret, archive = made
    root = tmp_path / "new" / "Diagnoser"
    (root / "exports").mkdir(parents=True)
    keep = root / "exports" / "keep.txt"
    keep.write_text("keep", encoding="utf-8")
    msg, _ok = run_restore(_new_machine(tmp_path), archive, root, secret, skip_raw=True, into_existing=True)
    assert keep.read_text(encoding="utf-8") == "keep"
    assert (root / "private" / "identities.json").exists() and "Left out" in msg


def test_init_s_untouched_starter_files_dont_block_a_restore(made, tmp_path, no_battery):
    from diagnoser.datainit import init_root

    fx, _cfg, secret, archive = made
    ctx = _new_machine(tmp_path)
    root = tmp_path / "new" / "Diagnoser"
    init_root(ctx, root)  # the owner ran init first, as the guide's §4 says for a first setup
    run_restore(ctx, archive, root, secret, skip_raw=True)
    restored = root / "private" / "identities.json"
    assert restored.read_bytes() == (fx.data_root / "private" / "identities.json").read_bytes()


def test_raw_files_need_a_folder_or_skip_raw(made, tmp_path):
    _fx, _cfg, secret, archive = made
    root = tmp_path / "new" / "Diagnoser"
    with pytest.raises(UserError, match="--originals-to"):
        run_restore(_new_machine(tmp_path), archive, root, secret)
    assert not root.exists()
    with pytest.raises(UserError, match="can't contain each other"):
        run_restore(_new_machine(tmp_path), archive, root, secret, raw_to=root / "raw")


def test_a_machine_toml_pointing_elsewhere_refuses_before_the_key_is_read(made, run, monkeypatch, tmp_path):
    from conftest import FakeTTY

    fx, _cfg, _secret, archive = made
    monkeypatch.setattr("sys.stdin", FakeTTY())
    asked = []
    monkeypatch.setattr("getpass.getpass", lambda label: asked.append(label) or "")
    code, _out, err = run(fx.ctx, "restore", str(archive), str(tmp_path / "other"), "--skip-originals")
    assert code != 0 and "different data root" in err and not asked


def test_restore_and_check_ask_for_the_key_only_in_a_terminal(made, run, monkeypatch, tmp_path, no_battery):
    fx, _cfg, _secret, archive = made
    monkeypatch.setattr("sys.stdin", io.StringIO(""))  # an agent's shell
    ctx = _new_machine(tmp_path)
    code, _out, err = run(ctx, "restore", str(archive), str(tmp_path / "new" / "Diagnoser"), "--skip-originals")
    assert code != 0 and "your own terminal" in err
    code, _out, err = run(fx.ctx, "backup", "--check", str(archive))
    assert code != 0 and "your own terminal" in err
    assert not (tmp_path / "new" / "Diagnoser").exists()


def test_the_cli_restores_on_a_new_machine(made, run, monkeypatch, tmp_path, no_battery):
    import getpass

    from conftest import FakeTTY

    _fx, _cfg, secret, archive = made
    monkeypatch.setattr("sys.stdin", FakeTTY())
    monkeypatch.setattr(getpass, "getpass", lambda _label: secret)
    ctx = _new_machine(tmp_path)
    root = tmp_path / "new" / "Diagnoser"
    code, out, err = run(ctx, "restore", str(archive), str(root), "--originals-to", str(tmp_path / "new" / "Medical"))
    assert code == 0, err
    assert "Restored" in out and "[raw_roots]" in out and "rebuild" in out
    assert str(tmp_path) not in out + err and secret not in out + err


def test_help_says_what_each_command_writes(capsys):
    from diagnoser.cli import build_parser

    parser = build_parser()
    for argv, words in ((["restore", "--help"], ("empty data root", "machine.toml", "never overwritten")),
                        (["backup", "--help"], ("writes nothing",))):
        with pytest.raises(SystemExit):
            parser.parse_args(argv)
        text = " ".join(capsys.readouterr().out.split())
        for w in words:
            assert w in text, (argv, w)
