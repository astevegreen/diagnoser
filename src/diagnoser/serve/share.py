"""The Share check page (PLAN §6 M6): run `share_check` and show the files, lines and terms it found.

The check runs on a POST, so another site can't start it, and its result is only this one response: it is
never stored. The routes are plain functions, so FastAPI runs them off the event loop.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from diagnoser import share_check
from diagnoser.errors import UserError


def share_router(state, render, load) -> APIRouter:
    from diagnoser.serve.app import build_nav_context

    router = APIRouter()

    def page(request: Request, status: int = 200, rep=None, error: str | None = None):
        cfg = load(state)
        return render(
            "share.html",
            status,
            mode=state.mode,
            rep=rep,
            error=error,
            nav=build_nav_context(state, request, cfg),
        )

    @router.get("/share-check")
    def share_page(request: Request):
        return page(request)

    @router.post("/share-check")
    def share_run(request: Request):
        cfg = load(state)
        if cfg is None or not cfg.data_root:
            return page(request, 422, error="this machine has no config yet: run `uv run diagnoser init <data root>` first")
        try:
            return page(request, rep=share_check.run(state.ctx, cfg))
        except UserError as exc:
            return page(request, 422, error=str(exc))

    return router
