"""`diagnoser backup` (PLAN §4.4, §7 Drive)."""

import pytest

from diagnoser.backup import decrypt_listing, new_key, run_backup
from diagnoser.errors import UserError


@pytest.fixture
def keyed(fx):
    import pyrage

    ident = pyrage.x25519.Identity.generate()
    cfg = fx.ctx.load()
    cfg.backup_recipients = [str(ident.to_public())]
    fx.ctx.save(cfg)
    return fx, cfg, str(ident)


def test_backup_round_trip(keyed, tmp_path):
    fx, cfg, secret = keyed
    dest = tmp_path / "usb"
    dest.mkdir()
    msg = run_backup(fx.ctx, cfg, dest)
    archives = list(dest.iterdir())
    assert len(archives) == 1 and archives[0].name.endswith(".tar.age")
    assert archives[0].read_bytes().startswith(b"age-encryption.org/v1")
    names = decrypt_listing(archives[0], secret)
    assert "manifest.json" in names
    assert "data/private/identities.json" in names
    assert any(n.startswith("raw/pa1/") for n in names)
    assert any(n.startswith("raw/pb1/") for n in names)
    assert not any("refcache" in n or n.split("/")[-1].startswith("._") or n.endswith(".DS_Store") for n in names)
    assert "Testperson" not in msg and str(dest) not in msg
    # A second backup the same day doesn't overwrite the first.
    run_backup(fx.ctx, cfg, dest)
    assert len(list(dest.iterdir())) == 2


def _decrypt(archive, secret) -> dict[str, bytes]:
    import io
    import tarfile

    import pyrage

    plain = pyrage.decrypt(archive.read_bytes(), [pyrage.x25519.Identity.from_str(secret)])
    with tarfile.open(fileobj=io.BytesIO(plain)) as tar:
        return {m.name: tar.extractfile(m).read() for m in tar.getmembers()}


def test_the_streamed_archive_holds_every_file_and_a_true_manifest(keyed, tmp_path):
    import hashlib
    import json

    fx, cfg, secret = keyed
    big = cfg.raw_roots["pa1"] / "big scan.pdf"
    big.write_bytes(bytes(range(256)) * 20_000)  # 5 MB, many pipe chunks
    dest = tmp_path / "usb"
    dest.mkdir()
    run_backup(fx.ctx, cfg, dest)
    (archive,) = dest.iterdir()  # only the encrypted archive: no plaintext or temporary file left
    files = _decrypt(archive, secret)
    assert files["raw/pa1/big scan.pdf"] == big.read_bytes()
    manifest = json.loads(files["manifest.json"])
    assert {f["name"] for f in manifest["files"]} == set(files) - {"manifest.json"}
    for f in manifest["files"]:
        assert f["size"] == len(files[f["name"]]) and f["sha256"] == hashlib.sha256(files[f["name"]]).hexdigest()


def test_a_file_that_grows_mid_read_is_cut_at_its_size_and_the_manifest_matches(tmp_path):
    import hashlib
    import io
    import json
    import tarfile

    from diagnoser import backup

    f = tmp_path / "growing.pdf"
    f.write_bytes(b"a" * 100_000)
    real_open = open

    class Growing:
        def __init__(self, fh):
            self.fh = fh

        def read(self, n=-1):
            with real_open(f, "ab") as more:
                more.write(b"b" * 1000)
            return self.fh.read(n)

    buf = io.BytesIO()
    orig = backup._Hashing.__init__
    backup._Hashing.__init__ = lambda self, fh: orig(self, Growing(fh))
    try:
        backup.write_tar(buf, [("raw/x/growing.pdf", f)], "desktop")
    finally:
        backup._Hashing.__init__ = orig
    buf.seek(0)
    with tarfile.open(fileobj=buf) as tar:
        data = tar.extractfile("raw/x/growing.pdf").read()
        manifest = json.loads(tar.extractfile("manifest.json").read())
    assert len(data) == 100_000 and manifest["files"][0]["sha256"] == hashlib.sha256(data).hexdigest()


def test_a_file_that_shrinks_mid_read_fails_the_backup(tmp_path):
    import io

    from diagnoser import backup

    f = tmp_path / "shrinking.pdf"
    f.write_bytes(b"a" * 100_000)
    orig = backup._Hashing.read

    def short(self, n=-1):
        data = orig(self, n)
        return data[: len(data) // 2]

    backup._Hashing.read = short
    try:
        with pytest.raises(OSError):
            backup.write_tar(io.BytesIO(), [("raw/x/shrinking.pdf", f)], "desktop")
    finally:
        backup._Hashing.read = orig


def test_a_failure_mid_stream_leaves_no_archive(keyed, tmp_path):
    import pyrage

    from diagnoser.backup import encrypt_stream

    _, cfg, _ = keyed
    recipients = [pyrage.x25519.Recipient.from_str(r) for r in cfg.backup_recipients]
    out = tmp_path / "usb"
    out.mkdir()

    def produce(w):
        w.write(b"x" * 300_000)
        raise OSError("a raw root went offline")

    with pytest.raises(OSError, match="offline"):
        encrypt_stream(produce, out / "b.tar.age", recipients)
    assert list(out.iterdir()) == []


def test_an_encryptor_failure_does_not_hang_the_writer(keyed, tmp_path, monkeypatch):
    import pyrage

    from diagnoser.backup import encrypt_stream

    def broken(reader, writer, recipients):
        reader.read(10)
        raise pyrage.EncryptError("disk full")

    monkeypatch.setattr(pyrage, "encrypt_io", broken)
    out = tmp_path / "usb"
    out.mkdir()
    with pytest.raises(pyrage.EncryptError):
        encrypt_stream(lambda w: w.write(b"x" * 5_000_000), out / "b.tar.age", [])
    assert list(out.iterdir()) == []


def test_memory_stays_small_however_large_the_archive(keyed, tmp_path):
    import tracemalloc

    import pyrage

    from diagnoser.backup import encrypt_stream

    _, cfg, _ = keyed
    recipients = [pyrage.x25519.Recipient.from_str(r) for r in cfg.backup_recipients]
    chunk = b"y" * 65536

    def produce(out):
        for _ in range(480):  # 30 MB
            out.write(chunk)

    tracemalloc.start()
    size = encrypt_stream(produce, tmp_path / "b.tar.age", recipients)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert size > 30_000_000 and peak < 3_000_000


def test_backup_leaves_out_excluded_folders(keyed, tmp_path):
    fx, cfg, secret = keyed
    excluded = fx.files["nfd"].parent  # an NFD folder name, matched in NFC
    root_token, root = next((t, r) for t, r in cfg.raw_roots.items() if excluded.is_relative_to(r))
    rel = excluded.relative_to(root).as_posix()
    cfg.exclude = [excluded]
    dest = tmp_path / "usb"
    dest.mkdir()
    run_backup(fx.ctx, cfg, dest)
    names = decrypt_listing(next(dest.iterdir()), secret)
    assert any(n.startswith(f"raw/{root_token}/") for n in names)  # the rest of that root is still there
    assert not any(n.startswith(f"raw/{root_token}/{rel}/") for n in names)


def test_backup_refuses_while_inbox_holds_unimported_files(keyed, tmp_path):
    fx, cfg, _ = keyed
    (fx.data_root / "inbox" / "Garmin export.zip").write_bytes(b"PK")
    dest = tmp_path / "usb"
    dest.mkdir()
    with pytest.raises(UserError, match="haven't been imported"):
        run_backup(fx.ctx, cfg, dest)
    assert not list(dest.iterdir())


def test_backup_refuses_a_destination_inside_the_data(keyed):
    fx, cfg, _ = keyed
    with pytest.raises(UserError):
        run_backup(fx.ctx, cfg, fx.data_root / "exports")
    with pytest.raises(UserError):
        run_backup(fx.ctx, cfg, cfg.raw_roots["pa1"])


def test_backup_needs_a_key(fx, tmp_path):
    with pytest.raises(UserError, match="No backup key"):
        run_backup(fx.ctx, fx.cfg, tmp_path)


def test_new_key_only_in_a_terminal(fx):
    import io

    with pytest.raises(UserError):
        new_key(fx.ctx, stdin=io.StringIO())


def test_new_key_saves_only_the_public_half(fx):
    from conftest import FakeTTY

    msg = new_key(fx.ctx, stdin=FakeTTY())
    secret = next(line.strip() for line in msg.splitlines() if line.strip().startswith("AGE-SECRET-KEY-"))
    toml = fx.ctx.machine_toml.read_text(encoding="utf-8")
    assert "age1" in toml and secret not in toml
