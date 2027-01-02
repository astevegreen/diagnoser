"""The Issues page and the phone queue."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from diagnoser.errors import UserError
from diagnoser.serve.messages import MESSAGES
from diagnoser.serve.nav import build_nav_context
from diagnoser.serve.page_base import (
    _EVENT_ID_RE, SCRIPT_CSP, ServeState, _auto_rebuild, _enhance_integrity, _has_checkin, _load, _profiles, _refilled, _refresh_form, _render,
    _resolve_profile, _set_profile_cookie,
)


def router(state: ServeState) -> APIRouter:
    r = APIRouter()

    def _issues_model(request: Request | None, cfg, profile: str) -> dict:
        from diagnoser import diaries as diary_log
        from diagnoser import issues

        tokens = [t for t, _ in _profiles(cfg.data_root if cfg else None)]
        chosen = _resolve_profile(request, tokens, profile)
        model = issues.page_model(cfg.data_root, chosen, cache_db=state.ctx.cache_db) if chosen else {}
        kept = diary_log.load(cfg.data_root, chosen) if chosen else None
        return {"profiles": tokens, "profile": chosen, "diaries_of": lambda issue_id: list(diary_log.linked(kept, issue_id)) if kept else [], **model}

    @r.get("/issues")
    async def issues_page(request: Request, profile: str = "", msg: str = "", undo: str = ""):
        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/", status_code=303)
        model = _issues_model(request, cfg, profile)
        if msg == "checkin_logged" and not _has_checkin(cfg.data_root, model["profile"], undo):
            msg = ""  # undone since, or another person's: as on Home, nothing is said to be saved
        undo_checkin = undo if msg in ("checkin_logged", "checkin_removed") and _EVENT_ID_RE.fullmatch(undo or "") else ""
        resp = _render(
            "issues.html",
            headers={"Content-Security-Policy": SCRIPT_CSP},
            mode=state.mode,
            message=MESSAGES.get(msg),
            rebuild_notice=state.pop_rebuild_notice(),
            error=None,
            enhance_sri=_enhance_integrity(),
            nav=build_nav_context(state, request, cfg, model.get("profile", "")),
            undo_checkin=undo_checkin,
            undo_restores=msg == "checkin_removed",
            **model,
        )
        if profile and profile in model.get("profiles", []):
            _set_profile_cookie(resp, profile)
        return resp

    @r.post("/issues/{profile}")
    async def issues_save(profile: str, request: Request):
        from diagnoser import issues

        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/issues", status_code=303)
        raw = await request.form()
        form: dict = {k: v for k, v in raw.items() if isinstance(v, str)}
        form["tests"] = [v for v in raw.getlist("tests") if isinstance(v, str)]  # a lab pick's ticks
        written: list[dict] = []
        try:
            msg = issues.act(cfg.data_root, profile, form, cfg.machine_id, written, cache_db=state.ctx.cache_db)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "the event file couldn't be written; try again"
            model = _issues_model(request, cfg, profile)
            resp = _render(
                "issues.html",
                422,
                headers={"Content-Security-Policy": SCRIPT_CSP},
                mode=state.mode,
                message=None,
                error=reason,
                enhance_sri=_enhance_integrity(),
                nav=build_nav_context(state, request, cfg, model.get("profile", profile)),
                from_paper=form if form.get("action") == "create" and form.get("symptom_doc") else None,
                **model,
            )
            return _refilled(resp, cfg.data_root, f"/issues/{profile}", form)
        if msg != "unchanged":
            _auto_rebuild(state, cfg)
        if msg == "checkin_logged" and written:
            undo = f"&undo={written[0]['id']}"
        elif msg == "checkin_removed" and written:
            undo = f"&undo={written[0]['checkin_id']}"
        else:
            undo = ""
        return RedirectResponse(f"/issues?profile={profile}&msg={msg}{undo}", status_code=303)

    def _phone_model(request: Request | None, cfg, profile: str) -> dict:
        from diagnoser import phone_queue

        tokens = [t for t, _ in _profiles(cfg.data_root)]
        chosen = _resolve_profile(request, tokens, profile)
        return {"profiles": tokens, "profile": chosen, **(phone_queue.page_model(cfg.data_root, chosen, state.ctx.cache_db) if chosen else {})}

    @r.get("/phone")
    async def phone_page(request: Request, profile: str = "", msg: str = ""):
        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/", status_code=303)
        model = _phone_model(request, cfg, profile)
        resp = _render(
            "phone.html",
            mode=state.mode,
            message=MESSAGES.get(msg),
            error=None,
            nav=build_nav_context(state, request, cfg, model.get("profile", "")),
            **model,
        )
        if profile and profile in model.get("profiles", []):
            _set_profile_cookie(resp, profile)
        return resp

    @r.post("/phone/{profile}")
    async def phone_save(profile: str, request: Request):
        from diagnoser import phone_queue

        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/phone", status_code=303)
        form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
        try:
            msg = phone_queue.act(cfg.data_root, profile, form, cfg.machine_id)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be written; try again"
            model = _phone_model(request, cfg, profile)
            return _render(
                "phone.html",
                422,
                mode=state.mode,
                message=None,
                error=reason,
                nav=build_nav_context(state, request, cfg, model.get("profile", profile)),
                typed=form,
                **model,
            )
        _refresh_form(state, cfg)
        if msg == "phone_note_logged":  # a check-in like the Issues page's, so the database follows it too
            _auto_rebuild(state, cfg)
        return RedirectResponse(f"/phone?profile={profile}&msg={msg}", status_code=303)

    return r
