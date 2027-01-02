"""The Genome page (PLAN §6 M2c): the profile's medication card and other Genome reports, listed as imported.

It only reads the cache (`genome_reports.page_model`); every value is the report's own, under its own column name.
"""

from __future__ import annotations

from fastapi import APIRouter, Request


def router(state) -> APIRouter:
    r = APIRouter()

    @r.get("/genome")
    async def genome(request: Request, profile: str = ""):
        from diagnoser import genome_reports, trends
        from diagnoser.serve.nav import build_nav_context
        from diagnoser.serve.page_base import _load, _render, _resolve_profile, _set_profile_cookie

        conn = trends.open_cache(state.ctx.cache_db)
        try:
            tokens = trends.profiles(conn) if conn is not None else []
            chosen = _resolve_profile(request, tokens, profile)
            model = genome_reports.page_model(conn, chosen)
        finally:
            if conn is not None:
                conn.close()
        cfg = _load(state)
        resp = _render(
            "genome.html",
            mode=state.mode,
            profiles=tokens,
            profile=chosen,
            nav=build_nav_context(state, request, cfg, chosen),
            **model,
        )
        if profile and profile in tokens:
            _set_profile_cookie(resp, profile)
        return resp

    return r
