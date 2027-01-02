"""The routes of the Possibilities page (possibilities.py). `create_app`'s middleware guards them like every other."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from diagnoser import possibilities
from diagnoser.errors import UserError

MESSAGES = {
    "hypothesis_saved": ("ok", "Saved."),
    "exclusion_added": ("ok", "Ruled out, with your reason kept. The next run sees it."),
    "exclusion_withdrawn": ("ok", "Withdrawn. It stays on the list below, with both dates."),
}


def router(state) -> APIRouter:
    from diagnoser.serve.nav import build_nav_context
    from diagnoser.serve.page_base import (
        _auto_rebuild, _load, _profiles, _render, _resolve_profile, _set_profile_cookie,
    )

    r = APIRouter()

    def page(request: Request, cfg, profile: str, status: int = 200, message=None, error=None, everything=False):
        tokens = [t for t, _ in _profiles(cfg.data_root)]
        chosen = _resolve_profile(request, tokens, profile)
        model = {}
        if chosen:
            try:
                model = possibilities.page_model(cfg.data_root, chosen, everything)
            except UserError as exc:  # a run file that doesn't fit; the message names the run and the key, never a value
                error, model = error or str(exc), {"unreadable": True}
            except OSError:  # its text can hold a path
                error, model = error or "a file couldn't be read; try again", {"unreadable": True}
        doc_names = {}
        if chosen:  # the type and date a document is named by; a missing cache just leaves the id alone
            from diagnoser import docname, trends

            conn = trends.open_cache(state.ctx.cache_db)
            try:
                doc_names = docname.lookup(conn, chosen)
            finally:
                if conn is not None:
                    conn.close()
        return _render(
            "possibilities.html",
            status,
            mode=state.mode,
            message=message,
            rebuild_notice=state.pop_rebuild_notice() if status == 200 else None,
            error=error,
            profiles=tokens,
            profile=chosen,
            nav=build_nav_context(state, request, cfg, chosen),
            doc_names=doc_names,
            **model,
        )

    @r.get("/possibilities")
    async def possibilities_page(request: Request, profile: str = "", msg: str = "", all: str = ""):
        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/", status_code=303)
        tokens = [t for t, _ in _profiles(cfg.data_root)]
        resp = page(request, cfg, profile, message=MESSAGES.get(msg), everything=all == "1")
        if profile and profile in tokens:
            _set_profile_cookie(resp, profile)
        return resp

    @r.post("/possibilities/{profile}")
    async def possibilities_save(profile: str, request: Request):
        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/possibilities", status_code=303)
        form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
        try:
            msg = possibilities.act(cfg.data_root, profile, form, cfg.machine_id)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            return page(request, cfg, profile, 422, error=str(exc) if isinstance(exc, UserError) else "the event file couldn't be written; try again")
        # As Issues and Medications do: the brief, `context` and agents refuse a cache behind the event files.
        _auto_rebuild(state, cfg)
        return RedirectResponse(f"/possibilities?profile={profile}&msg={msg}", status_code=303)

    return r
