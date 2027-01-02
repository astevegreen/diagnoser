"""Records & setup, the page that lists every upkeep page. What each one waits for: upkeep.py."""

from __future__ import annotations

from fastapi import APIRouter, Request

from diagnoser.serve.nav import build_nav_context
from diagnoser.serve.page_base import _load, _render
from diagnoser.serve.upkeep import PATH, groups, reading, summary


def router(state) -> APIRouter:
    r = APIRouter()

    @r.get(PATH)
    async def upkeep_page(request: Request):
        cfg = _load(state)
        statuses = reading(state, cfg, fresh=True)
        nav = build_nav_context(state, request, cfg)
        active = nav["active_profile"]
        return _render("upkeep.html", mode=state.mode, groups=groups(statuses, active["token"] if active else ""),
                       total=summary(statuses), nav=nav)

    return r
