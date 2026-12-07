"""Thin FastAPI router for the guided Setup page (`/setup`) and its pipeline actions."""

from __future__ import annotations

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from diagnoser import setup_page
from diagnoser.errors import GateRefused, UserError


def _logs_hint(state) -> str:
    return f"the demo log folder ({state.ctx.logs_dir})" if state.mode == "fixtures" else ("." + "local/logs")


def setup_router(state, render, load, messages: dict[str, tuple[str, str]]) -> APIRouter:
    from diagnoser.serve.app import build_nav_context

    router = APIRouter()

    def _page(request: Request, status: int = 200, msg: str = "", error: str | None = None, notice: tuple[str, str] | None = None):
        model = setup_page.page_model(state)
        banner = notice if notice is not None else messages.get(msg)
        return render(
            "setup.html",
            status,
            message=banner,
            error=error,
            nav=build_nav_context(state, request, model.get("cfg")),
            **model,
        )

    def _run_action(request: Request, action_fn):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        if not state.run_lock.acquire(blocking=False):
            return _page(request, 409, error="Another setup task is already running. Wait a moment and try again.")
        try:
            summary = action_fn(state, cfg)
        except GateRefused as exc:
            return _page(request, 403, error=setup_page.redact_message(state.ctx, cfg, str(exc)))
        except UserError as exc:
            return _page(request, 422, error=setup_page.redact_message(state.ctx, cfg, str(exc)))
        except Exception as exc:
            state.log(exc)
            return _page(
                request,
                500,
                error=f"That setup task couldn't finish. For details, look for the newest error file in {_logs_hint(state)}.",
            )
        finally:
            state.run_lock.release()
        state.set_setup_notice("ok", setup_page.redact_message(state.ctx, cfg, summary))
        return RedirectResponse("/setup", status_code=303)

    @router.get("/setup")
    async def setup_get(request: Request, msg: str = ""):
        notice = state.pop_setup_notice()
        return _page(request, msg=msg, notice=notice)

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
            reason = setup_page.redact_message(state.ctx, cfg, str(exc)) if isinstance(exc, UserError) else "The privacy list couldn't be saved; try again."
            return _page(request, 422, error=reason)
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
            reason = setup_page.redact_message(state.ctx, cfg, str(exc)) if isinstance(exc, UserError) else "Profile settings couldn't be saved; try again."
            return _page(request, 422, error=reason)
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
            return _page(request, 422, error=setup_page.redact_message(state.ctx, cfg, str(exc)))
        except Exception as exc:
            state.log(exc)
            return _page(request, 422, error="The key couldn't be saved to the system password vault; try again.")
        return RedirectResponse(f"/setup?msg={msg_code}#gemini-key", status_code=303)

    @router.post("/setup/excludes")
    async def setup_excludes(request: Request):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        raw = await request.form()
        folder_values = [v for v in raw.getlist("exclude_folder") if isinstance(v, str)]
        custom_text = str(raw.get("custom_excludes") or "")
        try:
            setup_page.save_excludes(state.ctx, cfg, folder_values, custom_text)
        except (UserError, OSError) as exc:
            reason = setup_page.redact_message(state.ctx, cfg, str(exc)) if isinstance(exc, UserError) else "Exclusions couldn't be saved; try again."
            return _page(request, 422, error=reason)
        return RedirectResponse("/setup?msg=excludes_saved#excludes", status_code=303)

    @router.post("/setup/run/inventory")
    def setup_run_inventory(request: Request):
        return _run_action(request, setup_page.run_inventory_action)

    @router.post("/setup/run/import")
    def setup_run_import(request: Request):
        return _run_action(request, setup_page.run_import_action)

    @router.post("/setup/run/rebuild")
    def setup_run_rebuild(request: Request):
        return _run_action(request, setup_page.run_rebuild_action)

    @router.get("/setup/run/extract")
    def setup_extract_preview(request: Request):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        has_key, _ = setup_page._has_gemini_key(state)
        try:
            preview = setup_page.preview_extract(cfg)
            error = None
        except UserError as exc:
            preview = None
            error = setup_page.redact_message(state.ctx, cfg, str(exc))
        return render(
            "setup_extract.html",
            200,
            mode=state.mode,
            cfg=cfg,
            preview=preview,
            has_gemini_key=has_key,
            error=error,
            nav=build_nav_context(state, request, cfg),
        )

    @router.post("/setup/run/extract")
    def setup_run_extract(request: Request, text_as_note: str = Form("")):
        local_note = text_as_note == "1"
        return _run_action(request, lambda s, c: setup_page.run_extract_action(s, c, text_as_note=local_note))

    return router
