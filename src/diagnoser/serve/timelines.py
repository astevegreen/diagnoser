"""The timeline charts' and the Garmin page's routes (PLAN §6 M2b), in their own router. Everything here only reads.

The charts sit under `/trends/`, the one path whose responses may carry their own policy (app.py's `protect`):
each chart's policy allows exactly its own two scripts, by hash.
"""

from __future__ import annotations

import re
from datetime import date

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response

from diagnoser.config import ConfigError
from diagnoser.layout import PROFILE


def _chart(html_of) -> Response:
    from diagnoser import trends

    try:
        html = html_of()
        csp = trends.chart_csp(html)
    except ValueError:
        # The chart failed its script check (trends.script_hashes): refuse it, with the page's own strict policy.
        return PlainTextResponse("This chart can't be shown: it didn't pass the page's script check.", status_code=422)
    return HTMLResponse(html, headers={"Content-Security-Policy": csp})


def router(state) -> APIRouter:
    r = APIRouter()

    def data_root():
        try:
            cfg = state.ctx.load()
        except ConfigError:
            return None
        return cfg.data_root if cfg is not None else None

    @r.get("/trends/{profile}/issue/{issue_id}.html")
    async def issue_chart(request: Request, profile: str, issue_id: str):
        from diagnoser import diaries, home_readings, issue_timeline, issues, trends
        from diagnoser.serve.page_base import _text_size, _theme

        root = data_root()
        if root is None or not re.fullmatch(PROFILE, profile):
            return PlainTextResponse("Not found.", status_code=404)
        conn = trends.open_cache(state.ctx.cache_db)
        try:
            m = issue_timeline.model(issues.load(root, profile), conn, profile, issue_id, date.today().isoformat(), home_readings.load(root, profile),
                                     diaries.load(root, profile))
        finally:
            if conn is not None:
                conn.close()
        if m is None:
            return PlainTextResponse("Not found.", status_code=404)
        return _chart(lambda: issue_timeline.chart_html(m, theme=_theme(request), text=_text_size(request)))

    def _garmin_chart(request: Request, profile: str, html_of) -> Response:
        from diagnoser import trends
        from diagnoser.serve.page_base import _text_size, _theme

        conn = trends.open_cache(state.ctx.cache_db) if re.fullmatch(PROFILE, profile) else None
        if conn is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            html = html_of(conn, profile, theme=_theme(request), text=_text_size(request))
        finally:
            conn.close()
        return _chart(lambda: html) if html else PlainTextResponse("Not found.", status_code=404)

    @r.get("/trends/{profile}/garmin/weekly.html")
    async def garmin_chart(request: Request, profile: str):
        from diagnoser import garmin_page

        return _garmin_chart(request, profile, garmin_page.chart_html)

    @r.get("/trends/{profile}/garmin/measured.html")
    async def measured_chart(request: Request, profile: str):
        from diagnoser import garmin_page

        return _garmin_chart(request, profile, garmin_page.measured_chart_html)

    @r.get("/garmin")
    async def garmin(request: Request, profile: str = ""):
        from diagnoser import garmin_page, trends
        from diagnoser.serve.nav import build_nav_context
        from diagnoser.serve.page_base import _load, _render, _resolve_profile, _set_profile_cookie

        conn = trends.open_cache(state.ctx.cache_db)
        try:
            tokens = trends.profiles(conn) if conn is not None else []
            chosen = _resolve_profile(request, tokens, profile)
            model = garmin_page.page_model(conn, chosen)
        finally:
            if conn is not None:
                conn.close()
        cfg = _load(state)
        resp = _render(
            "garmin.html",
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
