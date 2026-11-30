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
