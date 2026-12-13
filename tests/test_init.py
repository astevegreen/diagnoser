"""`diagnoser init` (PLAN §6, M0)."""

from pathlib import Path

import pytest

from diagnoser.config import Context
from diagnoser.datainit import init_root
from diagnoser.errors import UserError
from diagnoser.layout import MANAGED, check_layout


def _ctx(tmp_path):
    return Context(repo=tmp_path / "repo", app_data=tmp_path / "appdata", home=tmp_path / "home")


def test_init_creates_layout_and_config(tmp_path, no_battery):
    ctx = _ctx(tmp_path)
    root = tmp_path / "home" / "My Drive" / "Diagnoser"
    rep, notes = init_root(ctx, root)
    assert rep.ok
    assert all((root / m).is_dir() for m in MANAGED)
    cfg = ctx.load()
    assert cfg.machine_id == "desktop" and cfg.portable is False and cfg.data_root == root
    assert any("machine.toml" in n for n in notes)


def test_init_on_battery_marks_the_machine_portable(tmp_path, monkeypatch):
    from diagnoser import winsys

    monkeypatch.setattr(winsys, "has_battery", lambda: True)
    ctx = _ctx(tmp_path)
    init_root(ctx, tmp_path / "data")
    cfg = ctx.load()
    assert cfg.portable is True and cfg.machine_id == "laptop"


def test_init_is_idempotent_and_never_overwrites(tmp_path, no_battery):
    ctx = _ctx(tmp_path)
    root = tmp_path / "data"
    init_root(ctx, root)
    (root / "private" / "profiles.toml").write_text("[profiles.pa]\n", encoding="utf-8")
    rep, _ = init_root(ctx, root)
    assert rep.ok
    assert (root / "private" / "profiles.toml").read_text(encoding="utf-8") == "[profiles.pa]\n"


@pytest.mark.parametrize("where", ["relative", "repo", "appdata"])
def test_init_refuses_bad_roots(tmp_path, no_battery, where):
    ctx = _ctx(tmp_path)
    root = {"relative": Path("data"), "repo": tmp_path / "repo" / "data", "appdata": tmp_path / "appdata" / "d"}[where]
    with pytest.raises(UserError):
        init_root(ctx, root)


def test_init_refuses_a_second_data_root(tmp_path, no_battery):
    ctx = _ctx(tmp_path)
    init_root(ctx, tmp_path / "one")
    with pytest.raises(UserError):
        init_root(ctx, tmp_path / "two")


def test_init_refuses_overlap_with_a_raw_root(fx):
    with pytest.raises(UserError):
        init_root(fx.ctx, fx.cfg.raw_roots["pa1"] / "Diagnoser")


def test_init_cli_prints_counts_only(tmp_path, no_battery, run):
    ctx = _ctx(tmp_path)
    root = tmp_path / "home" / "My Drive" / "Diagnoser"
    code, out, err = run(ctx, "init", str(root))
    assert code == 0, err
    assert "Data root ready" in out
    assert str(tmp_path) not in out and "My Drive" not in out
    assert check_layout(root).ok


def _point_data_root_at(fx, root):
    """The same data root in machine.toml, so init gets past the 'different data root' refusal to the overlap check."""
    cfg = fx.ctx.load()
    cfg.data_root = root
    fx.ctx.save(cfg)


def test_init_refuses_a_raw_root_inside_the_data_root(fx):
    # Guards: the `is_within(raw, root)` half of the raw-root check in init_root.
    root = fx.cfg.raw_roots["pa1"].parent
    _point_data_root_at(fx, root)
    with pytest.raises(UserError, match=r"data root and raw root \w+ can.t contain each other"):
        init_root(fx.ctx, root)


def test_init_refuses_a_data_root_inside_a_raw_root_and_names_the_token(fx):
    # Guards: the `is_within(root, raw)` half, and the token in the message.
    root = fx.cfg.raw_roots["pa1"] / "Nested"
    _point_data_root_at(fx, root)
    with pytest.raises(UserError, match="data root and raw root pa1 can't contain each other"):
        init_root(fx.ctx, root)
    assert not root.exists()


def test_init_refuses_a_data_root_that_is_a_file(tmp_path, no_battery):
    # Guards: the `root.exists() and not root.is_dir()` check.
    ctx = _ctx(tmp_path)
    root = tmp_path / "data"
    root.write_text("not a folder", encoding="utf-8")
    with pytest.raises(UserError, match="isn't a folder"):
        init_root(ctx, root)
    assert root.read_text(encoding="utf-8") == "not a folder"
