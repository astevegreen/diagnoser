"""The person picker, the page's look, and the saves from Home's settings: a person's DNA sample and the agent data gate."""

from __future__ import annotations

import tomllib
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from diagnoser.config import ConfigError
from diagnoser.errors import UserError
from diagnoser.serve.nav import _safe_switch_target
from diagnoser.serve.page_base import (
    TEXT_COOKIE, THEME_COOKIE, THEMES, ServeState, _closed, _load, _profiles, _resolve_profile, _set_profile_cookie,
)


def router(state: ServeState) -> APIRouter:
    r = APIRouter()

    @r.post("/profile/switch")
    async def switch_profile(request: Request):
        form = await request.form()
        profile = str(form.get("profile") or "")
        raw_next = str(form.get("next") or "/")
        cfg = _load(state)
        tokens = [t for t, _ in _profiles(cfg.data_root)] if cfg is not None and cfg.data_root else []
        if profile not in tokens:
            return RedirectResponse("/", status_code=303)
        target = _safe_switch_target(raw_next, profile)
        resp = RedirectResponse(target, status_code=303)
        _set_profile_cookie(resp, profile)
        return resp

    async def keep_look(request: Request, cookie: str, field: str, allowed) -> RedirectResponse:
        """A look-only pick, kept in a cookie, then back to the same page. A value not in `allowed` clears it."""
        form = await request.form()
        value = str(form.get(field) or "")
        raw_next = str(form.get("next") or "/")
        try:
            cfg = _load(state)
            tokens = [t for t, _ in _profiles(cfg.data_root)] if cfg is not None and cfg.data_root else []
        except (ConfigError, OSError, tomllib.TOMLDecodeError, ValueError, AttributeError):
            tokens = []
        try:
            asked = (parse_qs(urlsplit(raw_next).query).get("profile") or [""])[0]
        except ValueError:  # a malformed path such as "//[x"; _safe_switch_target sends it home
            asked = ""
        profile = _resolve_profile(request, tokens, asked)
        target = _safe_switch_target(raw_next, profile)
        resp = RedirectResponse(target if profile else target.split("?", 1)[0], status_code=303)
        if value in allowed:
            resp.set_cookie(cookie, value, max_age=400 * 24 * 3600, httponly=True, samesite="strict", path="/")
        else:
            resp.delete_cookie(cookie, path="/", httponly=True, samesite="strict")
        return resp

    @r.post("/settings/theme")
    async def set_theme(request: Request):
        """Appearance only: a cookie the page reads for its colour scheme. No data, config or profile changes."""
        return await keep_look(request, THEME_COOKIE, "theme", THEMES)

    @r.post("/settings/text-size")
    async def set_text_size(request: Request):
        """Text size only: a cookie the page reads. No data, config or profile changes."""
        from diagnoser import trends

        return await keep_look(request, TEXT_COOKIE, "size", trends.TEXT_SCALES)

    return r


def saves_router(state: ServeState) -> APIRouter:
    """The saves, apart from `router` because Home's routes stand between the two."""
    r = APIRouter()

    @r.post("/settings/profile")
    async def save_profile_settings(request: Request):
        from diagnoser import genome

        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/", status_code=303)
        form = await request.form()
        profile = str(form.get("profile") or "")
        sample = str(form.get("genome_sample") or "")
        try:
            genome.set_sample(cfg.data_root, profile, sample)
        except UserError as exc:
            return _closed(request, 422, "Not saved", f"{exc}.")
        return RedirectResponse("/?msg=profile_saved", status_code=303)

    @r.post("/settings/agent-data")
    async def confirm_agent_data(request: Request):
        form = await request.form()
        cfg = _load(state)
        if cfg is None:
            return RedirectResponse("/?msg=noconfig", status_code=303)
        if form.get("claude_training_off") != "on" or form.get("antigravity_telemetry_off") != "on":
            return RedirectResponse("/?msg=both", status_code=303)
        cfg.agent_settings.claude_training_off = True
        cfg.agent_settings.antigravity_telemetry_off = True
        cfg.agent_settings.confirmed_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        cfg.agent_settings.not_used = False
        state.ctx.save(cfg)
        return RedirectResponse("/?msg=confirmed", status_code=303)

    @r.post("/settings/agent-data/not-used")
    async def agent_data_not_used():
        cfg = _load(state)
        if cfg is None:
            return RedirectResponse("/?msg=noconfig", status_code=303)
        cfg.agent_settings.claude_training_off = False
        cfg.agent_settings.antigravity_telemetry_off = False
        cfg.agent_settings.confirmed_at = None
        cfg.agent_settings.not_used = True
        state.ctx.save(cfg)
        return RedirectResponse("/?msg=agent_not_used", status_code=303)

    @r.post("/settings/agent-data/revoke")
    async def revoke_agent_data():
        cfg = _load(state)
        if cfg is None:
            return RedirectResponse("/?msg=noconfig", status_code=303)
        cfg.agent_settings.claude_training_off = False
        cfg.agent_settings.antigravity_telemetry_off = False
        cfg.agent_settings.confirmed_at = None
        cfg.agent_settings.not_used = False
        state.ctx.save(cfg)
        return RedirectResponse("/?msg=revoked", status_code=303)

    return r
