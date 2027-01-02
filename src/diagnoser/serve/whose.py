"""The page "This paper isn't mine" (not_mine.py): what will happen, whose it is instead, and the button. Undo is the
Restore that a dismissed paper has (`app.review_restore`). And the page that deletes a dismissed paper for good
(delete_paper.py), which has no undo."""

from __future__ import annotations

import re

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from diagnoser import delete_paper, not_mine, verifylock
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID, PROFILE

_DOC = re.compile(rf"{PROFILE}/{DOC_ID}")


def router(state) -> APIRouter:
    from diagnoser.serve.nav import build_nav_context
    from diagnoser.serve.page_base import _auto_rebuild, _load, _render

    r = APIRouter()

    def page(request: Request, cfg, profile: str, doc_id: str, status: int = 200, error: str | None = None, to: str | None = None):
        try:
            model = not_mine.about(cfg.data_root, profile, doc_id)
        except UserError as exc:
            model = {"profile": profile, "doc_id": doc_id, "closed": True}
            status, error = 422, error or str(exc)
        return _render("not_mine.html", status, mode=state.mode, error=error, picked=to, nav=build_nav_context(state, request, cfg, profile), **model)

    @r.get("/review/{profile}/{doc_id}/not-mine")
    def ask(request: Request, profile: str, doc_id: str):
        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        return page(request, cfg, profile, doc_id)

    @r.post("/review/{profile}/{doc_id}/not-mine")
    def take(request: Request, profile: str, doc_id: str, to: str = Form("")):
        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        try:
            not_mine.take_out(cfg.data_root, profile, doc_id, cfg.machine_id, to=to)
        except (UserError, OSError) as exc:
            if isinstance(exc, OSError):
                state.log(exc)
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be written; try again"
            return page(request, cfg, profile, doc_id, 422, reason, to)
        verifylock.hold(cfg.data_root, cfg.machine_id)
        _auto_rebuild(state, cfg)
        return RedirectResponse(f"/review?msg={'filed_under' if to else 'not_mine'}&undo={profile}/{doc_id}", status_code=303)

    def deleting(request: Request, cfg, profile: str, doc_id: str, status: int = 200, error: str | None = None):
        try:
            model = delete_paper.about(cfg.data_root, profile, doc_id)
        except UserError as exc:
            model = {"profile": profile, "doc_id": doc_id, "closed": True}
            status, error = 422, error or str(exc)
        return _render("delete_paper.html", status, mode=state.mode, error=error, nav=build_nav_context(state, request, cfg, profile), **model)

    @r.get("/review/{profile}/{doc_id}/delete")
    def ask_delete(request: Request, profile: str, doc_id: str):
        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        return deleting(request, cfg, profile, doc_id)

    @r.post("/review/{profile}/{doc_id}/delete")
    def delete(request: Request, profile: str, doc_id: str, sure: str = Form("")):
        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        if sure != "1":
            return deleting(request, cfg, profile, doc_id, 422, "tick the box first, since this can't be undone")
        try:
            delete_paper.delete(cfg.data_root, profile, doc_id, cfg.machine_id)
        except UserError as exc:
            return deleting(request, cfg, profile, doc_id, 422, str(exc))
        except OSError as exc:
            state.log(exc)
            return deleting(request, cfg, profile, doc_id, 422, "a file couldn't be deleted, so some of it may still be here. Try again")
        verifylock.hold(cfg.data_root, cfg.machine_id)
        _auto_rebuild(state, cfg)
        return RedirectResponse("/review?msg=deleted_for_good", status_code=303)

    return r
