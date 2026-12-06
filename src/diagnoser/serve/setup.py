"""Thin FastAPI router for the guided Setup page (`/setup`)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from diagnoser import setup_page
from diagnoser.errors import UserError


def setup_router(state, render, load, messages: dict[str, tuple[str, str]]) -> APIRouter:
    router = APIRouter()

    def _page(status: int = 200, msg: str = "", error: str | None = None):
        model = setup_page.page_model(state)
        return render("setup.html", status, message=messages.get(msg), error=error, **model)

    @router.get("/setup")
    async def setup_get(msg: str = ""):
        return _page(msg=msg)

    @router.post("/setup/identities")
    async def setup_identities(request: Request):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        raw = await request.form()
        form = {k: v for k, v in raw.items() if isinstance(v, str)}
        profile = form.get("profile", "")
        try:
            setup_page.save_identities(cfg.data_root, profile, form)
        except (UserError, OSError) as exc:
            reason = str(exc) if isinstance(exc, UserError) else "The privacy list couldn't be saved; try again."
            return _page(422, error=reason)
        return RedirectResponse("/setup?msg=identities_saved#identities", status_code=303)

    @router.post("/setup/profiles")
    async def setup_profiles(request: Request):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        raw = await request.form()
        form = {k: v for k, v in raw.items() if isinstance(v, str)}
        profile = form.get("profile", "")
        try:
            setup_page.save_profile(cfg.data_root, profile, form)
        except (UserError, OSError) as exc:
            reason = str(exc) if isinstance(exc, UserError) else "Profile settings couldn't be saved; try again."
            return _page(422, error=reason)
        return RedirectResponse("/setup?msg=setup_profile_saved#profiles", status_code=303)

    @router.post("/setup/gemini-key")
    async def setup_gemini_key(request: Request):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        raw = await request.form()
        key = str(raw.get("gemini_key") or "")
        try:
            msg_code = setup_page.save_gemini_key(state, key)
        except UserError as exc:
            return _page(422, error=str(exc))
        except Exception as exc:
            state.log(exc)
            return _page(422, error="The key couldn't be saved to the system password vault; try again.")
        return RedirectResponse(f"/setup?msg={msg_code}#gemini-key", status_code=303)

    return router
