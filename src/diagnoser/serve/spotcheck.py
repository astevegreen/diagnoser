"""The routes of the FHIR spot-check page (spotcheck.py). `create_app`'s middleware guards them like every other."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from diagnoser import spotcheck
from diagnoser.errors import UserError

MESSAGES = {
    "spot_checked": ("ok", "Saved: the sample matches its source."),
    "unchanged": ("warn", "Nothing changed: that version was already checked."),
}


def router(state) -> APIRouter:
    from diagnoser.serve.nav import build_nav_context
    from diagnoser.serve.page_base import _load, _render

    r = APIRouter()

    def page(request: Request, cfg, status: int = 200, message=None, error=None):
        return _render(
            "spot_check.html",
            status,
            mode=state.mode,
            message=message,
            error=error,
            nav=build_nav_context(state, request, cfg),
            **spotcheck.page_model(cfg.data_root),
        )

    @r.get("/spot-check")
    async def spot_check_page(request: Request, msg: str = ""):
        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/", status_code=303)
        return page(request, cfg, message=MESSAGES.get(msg))

    @r.post("/spot-check/{profile}/{doc_id}")
    async def spot_check_save(profile: str, doc_id: str, request: Request):
        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/", status_code=303)
        seen = (await request.form()).get("seen")
        try:
            msg = spotcheck.confirm(cfg.data_root, profile, doc_id, seen if isinstance(seen, str) else "", cfg.machine_id)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            return page(request, cfg, 422, error=str(exc) if isinstance(exc, UserError) else "the event file couldn't be written; try again")
        return RedirectResponse(f"/spot-check?msg={msg}", status_code=303)

    return r
