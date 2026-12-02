"""The Share check page (PLAN §6 M6): run `share_check` and show the files, lines and terms it found.

The check runs on a POST, so another site can't start it, and its result is only this one response: it is
never stored. The routes are plain functions, so FastAPI runs them off the event loop.
"""

from __future__ import annotations

from fastapi import APIRouter

from diagnoser import share_check
from diagnoser.errors import UserError


def share_router(state, render, load) -> APIRouter:
    router = APIRouter()

    def page(status: int = 200, rep=None, error: str | None = None):
        return render("share.html", status, mode=state.mode, rep=rep, error=error)

    @router.get("/share-check")
    def share_page():
        return page()

    @router.post("/share-check")
    def share_run():
        cfg = load(state)
        if cfg is None or not cfg.data_root:
            return page(422, error="this machine has no config yet: run `uv run diagnoser init <data root>` first")
        try:
            return page(rep=share_check.run(state.ctx, cfg))
        except UserError as exc:
            return page(422, error=str(exc))

    return router
