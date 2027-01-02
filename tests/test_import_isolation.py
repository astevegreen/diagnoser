"""The page's Import and the CLI's `import` run one list of importers; one failing does not stop the rest."""

import shutil

import pytest

from test_live_progress_and_extract_controls import _make_client

from diagnoser import backup, cli, fhir, garmin, genome, phone, setup_actions, wearables


def _record(monkeypatch, calls):
    for mod, key in ((garmin, "garmin"), (wearables, "wearables"), (fhir, "fhir"), (genome, "genome"), (phone, "phone")):
        real = mod.run_import

        def spy(*a, _real=real, _key=key, **k):
            calls.append(_key)
            return _real(*a, **k)

        monkeypatch.setattr(mod, "run_import", spy)


def test_the_page_and_the_cli_run_the_same_importers_in_the_same_order(fx, monkeypatch):
    calls: list[str] = []
    _record(monkeypatch, calls)
    cli.run_imports(fx.ctx, fx.ctx.load(), lambda *a, **k: None)
    cli_calls, calls[:] = list(calls), []
    state, _ = _make_client(fx, mode="real")
    setup_actions.run_import_action(state, fx.ctx.load())
    assert calls == cli_calls
    assert set(calls) == {s.key for s in cli.importers()} == {"garmin", "wearables", "fhir", "genome", "phone"}


def test_the_page_imports_a_wearable_file(fx, monkeypatch):
    seen = []
    real = wearables.run_import
    monkeypatch.setattr(wearables, "run_import", lambda *a, **k: seen.append(1) or real(*a, **k))
    state, _ = _make_client(fx, mode="real")
    msg = setup_actions.run_import_action(state, fx.ctx.load())
    assert seen and "wearable file(s)" in msg


def test_a_moved_file_that_fails_is_reported_and_the_other_importers_still_run(fx, monkeypatch):
    shutil.copyfile(fx.files["garmin_zip"], fx.data_root / "inbox" / "garmin-export.zip")

    def boom(*a, **k):
        raise PermissionError("C:/some/private/name.zip")

    monkeypatch.setattr(shutil, "move", boom)
    calls: list[str] = []
    _record(monkeypatch, calls)
    state, _ = _make_client(fx, mode="real")
    msg = setup_actions.run_import_action(state, fx.ctx.load())
    assert calls == ["garmin", "wearables", "fhir", "genome", "phone"]
    assert "0 Garmin export(s)" in msg and "Garmin export(s) could not be imported" in msg
    assert "private" not in msg
    assert (fx.data_root / "inbox" / "garmin-export.zip").exists()


def test_an_importer_that_raises_is_collected_and_the_cli_exits_non_zero(fx, monkeypatch):
    calls: list[str] = []
    _record(monkeypatch, calls)

    def boom(*a, **k):
        raise OSError("C:/some/private/name.json")

    monkeypatch.setattr(fhir, "run_import", boom)
    said: list[str] = []
    log, failed = cli.run_imports_checked(fx.ctx, fx.ctx.load(), lambda t="", err=False: said.append(t))
    assert failed and log
    assert "garmin" in calls and "phone" in calls
    assert any("FHIR bundle(s): the importer stopped (OSError)" in s for s in said)
    assert not any("private" in s for s in said)

    state, _ = _make_client(fx, mode="real")
    msg = setup_actions.run_import_action(state, fx.ctx.load())
    assert "FHIR bundle(s) importer stopped (OSError)" in msg and "private" not in msg


def test_backup_goes_on_when_an_importer_fails(fx, monkeypatch):
    monkeypatch.setattr(garmin, "run_import", lambda *a, **k: (_ for _ in ()).throw(OSError("x")))
    log = backup.import_inbox(fx.ctx, fx.ctx.load())
    assert log


def _args(refs=False):
    import argparse

    return argparse.Namespace(refs=refs)


def test_cmd_import_exits_1_when_an_importer_stopped_and_0_otherwise(fx, monkeypatch):
    said: list[str] = []
    assert cli.cmd_import(fx.ctx, _args(), lambda t="", err=False: said.append(t)) == 0
    monkeypatch.setattr(garmin, "run_import", lambda *a, **k: (_ for _ in ()).throw(OSError("x")))
    assert cli.cmd_import(fx.ctx, _args(), lambda t="", err=False: said.append(t)) == 1


def test_a_refusal_runs_the_rest_writes_the_log_and_prints_no_counts(fx, monkeypatch):
    from diagnoser.errors import UserError

    calls: list[str] = []
    _record(monkeypatch, calls)
    fx.ctx.logs_dir.mkdir(parents=True, exist_ok=True)
    before = set(fx.ctx.logs_dir.iterdir())

    def refuse(*a, **k):
        raise UserError("the list can't be used")

    monkeypatch.setattr(fhir, "run_import", refuse)
    monkeypatch.setattr(garmin, "run_import", lambda *a, **k: (_ for _ in ()).throw(OSError("x")))
    said: list[str] = []
    with pytest.raises(UserError, match="the list can't be used"):
        cli.run_imports_checked(fx.ctx, fx.ctx.load(), lambda t="", err=False: said.append(t))
    assert "phone" in calls and "genome" in calls
    assert said == []
    (log,) = set(fx.ctx.logs_dir.iterdir()) - before
    assert "importer stopped (OSError)" in log.read_text(encoding="utf-8")

    state, _ = _make_client(fx, mode="real")
    with pytest.raises(UserError):
        setup_actions.run_import_action(state, fx.ctx.load())
    assert len(set(fx.ctx.logs_dir.iterdir()) - before) == 2


def test_the_backup_finishes_and_says_so_when_an_importer_stopped(fx, monkeypatch, tmp_path):
    stopped: list[str] = []
    monkeypatch.setattr(garmin, "run_import", lambda *a, **k: (_ for _ in ()).throw(OSError("x")))
    assert backup.import_inbox(fx.ctx, fx.ctx.load(), stopped=stopped)
    assert stopped == ["OSError"]


def test_a_bundle_imported_but_not_moved_says_so(fx, monkeypatch):
    shutil.copyfile(fx.files["fhir_bundle"], fx.data_root / "inbox" / "bundle.json")
    monkeypatch.setattr(shutil, "move", lambda *a, **k: (_ for _ in ()).throw(PermissionError("C:/private/x")))
    rep = fhir.run_import(fx.data_root, fx.ctx.load().machine_id)
    assert rep.imported == 1
    assert rep.problems and "imported, but could not be moved" in rep.problems[0]
    assert "private" not in rep.problems[0]
