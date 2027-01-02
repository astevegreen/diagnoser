"""The Setup page's one-press steps, and its backup card."""

from __future__ import annotations

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from diagnoser import backup, setup_actions, setup_fixes
from diagnoser.errors import UserError
from diagnoser.serve.setup_parts import _typed_folder


def runs_router(_run_action) -> APIRouter:
    router = APIRouter()

    @router.post("/setup/run/inventory")
    def setup_run_inventory(request: Request):
        return _run_action(request, setup_actions.run_inventory_action, action="inventory")

    @router.post("/setup/run/import")
    def setup_run_import(request: Request):
        return _run_action(request, setup_actions.run_import_action, action="import")

    @router.post("/setup/run/refs")
    def setup_run_refs(request: Request):
        return _run_action(request, setup_actions.run_refs_action, action="refs")

    @router.post("/setup/run/rebuild")
    def setup_run_rebuild(request: Request):
        return _run_action(request, setup_actions.run_rebuild_action, action="rebuild")

    return router


def backup_runs_router(state, load, _page, _run_action) -> APIRouter:
    router = APIRouter()

    @router.post("/setup/run/backup")
    def setup_run_backup(request: Request, backup_dest: str = Form("")):
        cleaned = (backup_dest or "").strip()
        extra_labels = {cleaned: "backup destination"} if len(cleaned) >= 3 else None
        return _run_action(
            request,
            lambda s, c: setup_actions.run_backup_action(s, c, backup_dest),
            action="backup",
            extra_labels=extra_labels,
            active_section="backup",
            sent=_typed_folder(backup_dest),
        )

    @router.post("/setup/backup/folder")
    def setup_backup_folder(request: Request, backup_dest: str = Form("")):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        cleaned = (backup_dest or "").strip()
        try:
            notice = setup_actions.choose_backup_folder(state, cfg, backup_dest)
        except UserError as exc:
            reason, fixes = setup_fixes.explain_error(
                state.ctx, cfg, str(exc),
                extra_labels={cleaned: "backup destination"} if len(cleaned) >= 3 else None, action="backup",
            )
            return _page(request, 422, error=reason, error_fixes=fixes, active_section="backup", sent=_typed_folder(backup_dest))
        return _page(request, 200, notice=notice, active_section="backup")

    @router.post("/setup/backup/confirm-key")
    def setup_backup_confirm_key(request: Request, fingerprint: str = Form("")):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        try:
            text = backup.confirm_shared_key(state.ctx, fingerprint)
        except (UserError, OSError) as exc:
            reason = str(exc) if isinstance(exc, UserError) else "The key couldn't be saved, so nothing was changed. Try again."
            return _page(request, 422, error=reason, active_section="backup")
        return _page(request, 200, notice=("ok", text), active_section="backup")

    @router.get("/setup/backup/folder")
    @router.get("/setup/backup/confirm-key")
    def setup_backup_reload():
        """A reload or profile switch after one of the forms above lands back on the card."""
        return RedirectResponse("/setup#backup", status_code=303)

    return router
