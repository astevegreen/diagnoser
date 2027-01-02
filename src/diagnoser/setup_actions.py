"""The Setup page's one-press steps other than reading papers: scanning, importing, reference data, updating the database and backing up."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from diagnoser import backup, cli, fhir, gates, inventory, rebuild, skipped
from diagnoser.config import ConfigError, Context, MachineConfig
from diagnoser.errors import UserError
from diagnoser.paths import is_within
from diagnoser.serve.tasks import TaskCancelled
from diagnoser.setup_fixes import _write_action_log


def validate_backup_dest(ctx: Context, cfg: MachineConfig, raw_dest: str) -> Path:
    backup.require_key(cfg)
    return backup_folder(ctx, cfg, raw_dest)


def backup_folder(ctx: Context, cfg: MachineConfig, raw_dest: str) -> Path:
    """The folder typed on Setup, or the saved one when none was; refused when a backup couldn't go there."""
    cleaned = (raw_dest or "").strip()
    saved = not cleaned and cfg.backup_destination is not None  # the home page's one-click backup sends no folder
    if saved:
        cleaned = str(cfg.backup_destination)
    if not cleaned:
        raise UserError("Enter an existing destination folder on an external disk.")
    dest = Path(cleaned)
    if saved and not dest.is_dir():
        raise UserError("The backup folder used last time isn't there. Plug in the external disk, or enter a folder in Setup.")
    if not dest.is_absolute() or not dest.is_dir():
        raise UserError("Enter an existing absolute folder path on an external disk.")
    for label, inside in (
        ("the data root", cfg.data_root),
        ("the repo", ctx.repo),
        ("the app-data folder", ctx.app_data),
        *(("one of your records folders", p) for p in cfg.raw_roots.values()),
    ):
        if inside is not None and is_within(dest, inside):
            raise UserError(f"The destination can't be inside {label}.")
    return dest


def files_here(inv: inventory.Inventory) -> int:
    """How many different files the last scan found: a long text read in parts is one, also when another
    file holds all its parts."""
    return len({e.file_sha256 for e in [*inv.entries.values(), *inv.long_texts.values()] if not e.missing})


def run_inventory_action(state: Any, cfg: MachineConfig, *, on_progress=None, cancel=None) -> str:
    """Run inventory scan and return a plain-English counts-only summary."""
    gates.check_encryption(state.ctx, cfg, what="Scan record folders")
    if not cfg.raw_roots:
        raise UserError("No record folders are configured in your machine settings yet.")
    extra: dict[str, Any] = {}
    if on_progress is not None:
        extra["on_progress"] = on_progress
    if cancel is not None:
        extra["cancel"] = cancel
    rep = inventory.scan(cfg, **extra)
    inventory.write(cfg, rep.inventory)
    _write_action_log(state.ctx.logs_dir, "inventory", inventory.details(rep))

    total = files_here(rep.inventory)
    pending = len(inventory.needs_profile(rep.inventory, rep.owners))
    parts = [f"Scanned {total} file(s) ({rep.new} new, {rep.newly_missing} missing)."]
    if rep.long_texts:
        parts.append(
            f"{rep.long_texts} text(s) too long to read in one go were split into {rep.new_parts + rep.kept_parts} part(s): "
            f"{rep.new_parts} new" + (f" and {rep.kept_parts} already known." if rep.kept_parts else ".")
        )
    if pending:
        parts.append(f"{pending} file(s) from a shared folder need a person assigned.")
    return " ".join(parts)


def run_import_action(state: Any, cfg: MachineConfig, *, on_progress=None, cancel=None) -> str:
    """Run every importer the CLI's `import` runs (one shared list) and return plain-English counts."""
    gates.check_encryption(state.ctx, cfg, what="Import inbox files")
    assert cfg.data_root is not None

    def _check_cancel(done_steps: int) -> None:
        if cancel is not None and cancel.is_set():
            raise TaskCancelled(f"Import cancelled after {done_steps} of {len(cli.importers())} step(s).")

    run = cli.run_all_imports(cfg, on_step=on_progress, check_cancel=_check_cancel, cache_db=state.ctx.cache_db)
    notes = run.failure_notes()
    problems = run.problems() + notes
    if problems:
        _write_action_log(state.ctx.logs_dir, "import", "\n".join(problems))
    if run.refused is not None:  # a refusal with the project's own message, as before, after the log is written
        raise run.refused

    steps = {s.key: s for s in cli.importers()}
    counts = [f"{run.reports[k].imported} {steps[k].label}" for k in steps if k in run.reports]
    msg = f"Import complete: {', '.join(counts)} imported."
    hints: list[str] = []
    for key, what in (
        ("garmin", "Garmin export(s) could not be imported (check Garmin owner under About each person on Setup; the import log gives the reason)"),
        ("fhir", "FHIR bundle(s) were not imported or were left in your inbox (check Inventory or your inbox)"),
        ("wearables", "wearable file(s) were left in your inbox (see the Source map page)"),
        ("phone", "phone check-in(s) need attention on Phone queue"),
    ):
        n = len(getattr(run.reports.get(key), "problems", []))
        if n:
            hints.append(f"{n} {what}")
    if "fhir" in run.reports and (again := fhir.said_again(run.reports["fhir"])):
        hints.append(again)
    folders = [run.reports[k] for k in ("garmin", "wearables") if k in run.reports]
    if n := sum(getattr(r, "repaired", 0) for r in folders):
        hints.append(f"{n} import folder(s) that couldn't be read were read again from the archived original; press Update database to use them")
    if bad := [s for r in folders for s in getattr(r, "skipped_folders", [])]:
        hints.append(f"{len(bad)} import folder(s) can't be read and were skipped: {'; '.join(bad)}")
    if copies := getattr(run.reports.get("phone"), "copies_differ", []):
        hints.append(f"{len(copies)} second copy(ies) of a phone response differ from the first, and only one is counted: {'; '.join(copies)}")
    hints += [f"the {steps[k].label} importer stopped ({why}); the others still ran" for k, why in run.failed.items()]
    if hints:
        msg += " " + "; ".join(hints) + "."
    return msg


def run_refs_action(state: Any, cfg: MachineConfig, *, on_progress=None, cancel=None, on_failed=None) -> str:
    """Look up the medication and supplement names `import --refs` looks up; returns counts only.

    Only the names go to RxNav, openFDA and NIH's DSLD. Each run is capped, so a long list needs several runs.
    `on_failed` is called with the number of lookups that got no answer (offline, a service down), when any did.
    """
    if getattr(state, "mode", "real") == "fixtures":
        raise UserError(
            "Demo mode never calls outside services. "
            "Start Diagnoser normally when you're ready to look up your own medication names."
        )
    gates.check_encryption(state.ctx, cfg, what="Look up medication names")
    assert cfg.data_root is not None
    if cancel is not None and cancel.is_set():
        raise TaskCancelled("Look-up cancelled before it started.")
    if on_progress is not None:
        on_progress(0, 1)
    lines: list[str] = []
    failed = cli._fetch_refs(cfg.data_root, lines.append)
    if failed and on_failed is not None:
        on_failed(failed)
    if on_progress is not None:
        on_progress(1, 1)
    return " ".join(lines) + " Press Update database to use them."


def run_rebuild_action(state: Any, cfg: MachineConfig) -> str:
    """Rebuild the local SQLite database and return plain-English counts."""
    gates.check_encryption(state.ctx, cfg, what="Update database")
    counts, _removed = rebuild.run_rebuild(state.ctx, cfg)
    n = sum(counts.get(k, 0) for k in skipped.COUNTS)
    more = f" {n} item(s) were skipped or need a look: the warning at the top of the page lists them." if n else ""
    return (
        f"Database updated: {counts.get('profiles', 0)} profile(s), "
        f"{counts.get('documents', 0)} document(s), "
        f"{counts.get('regimen_items', 0)} medication(s), and "
        f"{counts.get('issues', 0)} health issue(s).{more}"
    )


def run_backup_action(
    state: Any,
    cfg: MachineConfig,
    backup_dest: str,
    *,
    on_progress=None,
    cancel=None,
) -> str:
    """Run encrypted backup to `backup_dest` and return plain-English summary."""
    if getattr(state, "mode", "real") == "fixtures":
        raise UserError(
            "Demo mode cannot write an encrypted backup to disk. "
            "Start Diagnoser normally when you're ready to back up your own records."
        )
    gates.check_encryption(state.ctx, cfg, what="Run encrypted backup")
    dest = validate_backup_dest(state.ctx, cfg, backup_dest)
    extra: dict[str, Any] = {}
    if on_progress is not None:
        extra["on_progress"] = on_progress
    if cancel is not None:
        extra["cancel"] = cancel
    summary = backup.run_backup(state.ctx, cfg, dest, **extra)
    remember_backup_dest(state.ctx, dest)
    return summary


def backup_level(ctx: Context) -> str:
    """How the message of a backup this computer just finished is shown: "ok" only when everything was imported."""
    status = backup.own_status(ctx)
    return "ok" if status is not None and not status["not_imported"] and not status.get("import_stopped") else "warn"


def choose_backup_folder(state: Any, cfg: MachineConfig, raw_dest: str) -> tuple[str, str]:
    """Check the backup folder and save it, before any backup runs; returns the notice (level, text)."""
    if getattr(state, "mode", "real") == "fixtures":
        raise UserError("Demo mode doesn't save a backup folder. Start Diagnoser normally to choose one for your own records.")
    dest = backup_folder(state.ctx, cfg, raw_dest)
    remember_backup_dest(state.ctx, dest)
    saved = state.ctx.load()
    if saved is None or saved.backup_destination != dest:
        raise UserError("The backup folder is usable, but it couldn't be saved. Try again, or enter it when you run the backup.")
    warnings = backup.dest_warnings(cfg, dest)
    if warnings:
        return "warn", "Saved the backup folder, but look at this first: " + " ".join(warnings)
    return "ok", "Saved the backup folder. Leave the box empty and press Run encrypted backup to use it."


def remember_backup_dest(ctx: Context, dest: Path) -> None:
    """Keep the folder a backup just wrote to, or the owner chose, in machine.toml, so the home page can run the next one in one click.

    Re-reads the config so a setting changed while the backup ran isn't overwritten; a failed save only costs the shortcut."""
    try:
        cfg = ctx.load()
        if cfg is None or cfg.backup_destination == dest:
            return
        cfg.backup_destination = dest
        ctx.save(cfg)
    except (OSError, ConfigError):
        pass
