"""The tour's own page and its buttons. What a step is and how the tour moves on: tour.py."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from diagnoser.serve.nav import build_nav_context
from diagnoser.serve.page_base import PROFILE_COOKIE, _load, _profiles, _render, _resolve_profile
from diagnoser.serve.tour import SCRIPT_FILE, TourRun, advance, load, mark_seen, reset_demo, step_url


def router(state) -> APIRouter:
    r = APIRouter()

    def active_profile(request: Request) -> str:
        try:
            cfg = _load(state)
            tokens = [t for t, _ in _profiles(cfg.data_root)] if cfg is not None and cfg.data_root else []
        except Exception:
            tokens = []
        return _resolve_profile(request, tokens)

    @r.get("/tour")
    async def tour_page(request: Request, done: str = ""):
        tour = load()
        profile = active_profile(request)
        finished = done == "1" and state.tour_finished
        return _render(
            "tour.html",
            mode=state.mode,
            walk=tour,  # not `tour`: that name is the marker function in every template
            running=state.tour is not None,
            run_n=(state.tour.index + 1) if state.tour is not None else 0,
            finished=finished,
            can_launch=state.launch_tour is not None,
            nav=build_nav_context(state, request, None, profile),
        )

    @r.post("/tour/launch")
    async def tour_launch(request: Request):
        """The real page's button: the tour opens in a demo window of its own, a separate program on made-up data."""
        if state.mode == "fixtures":
            return RedirectResponse("/tour", status_code=303)
        if state.launch_tour is None:
            return RedirectResponse("/tour", status_code=303)
        try:
            state.launch_tour()
        except Exception as exc:  # its text can hold a path
            state.log(exc)
            resp = RedirectResponse("/?msg=tour_failed", status_code=303)
        else:
            resp = RedirectResponse("/?msg=tour_opening", status_code=303)
        mark_seen(resp, request, active_profile(request))
        return resp

    @r.post("/tour/not-now")
    async def tour_not_now(request: Request):
        resp = RedirectResponse("/", status_code=303)
        mark_seen(resp, request, active_profile(request))
        return resp

    @r.post("/tour/start")
    async def tour_start(request: Request):
        if state.mode != "fixtures":
            return RedirectResponse("/tour", status_code=303)
        tour = load()
        form = await request.form()
        chapter = str(form.get("chapter") or "")
        first = next((c.first for c in tour.chapters if c.key == chapter), 0)
        await run_in_threadpool(reset_demo, state)  # a few seconds of building; the server keeps answering
        state.tour = TourRun(index=first)
        state.tour_finished = False
        resp = RedirectResponse(step_url(tour, tour.steps[first]), status_code=303)
        resp.set_cookie(PROFILE_COOKIE, tour.profile, httponly=True, samesite="strict", path="/")
        mark_seen(resp, request, tour.profile)
        return resp

    def go(index: int) -> RedirectResponse:
        tour = load()
        if state.tour is None:
            return RedirectResponse("/tour?done=1" if state.tour_finished else "/tour", status_code=303)
        resp = RedirectResponse(step_url(tour, tour.steps[index]), status_code=303)
        resp.set_cookie(PROFILE_COOKIE, tour.profile, httponly=True, samesite="strict", path="/")
        return resp

    @r.get("/tour/continue")
    async def tour_continue():
        if state.mode != "fixtures" or state.tour is None:
            return RedirectResponse("/tour", status_code=303)
        return go(state.tour.index)

    @r.post("/tour/next")
    async def tour_next(request: Request):
        if state.mode != "fixtures" or state.tour is None:
            return RedirectResponse("/tour", status_code=303)
        tour = load()
        form = await request.form()
        index = state.tour.index
        if str(form.get("step") or "") == tour.steps[index].key:  # a stale panel's button moves nothing
            advance(state, tour, index)
            if state.tour is not None:
                state.tour.just_done = ""
        return go(state.tour.index if state.tour is not None else 0)

    @r.post("/tour/back")
    async def tour_back(request: Request):
        if state.mode != "fixtures" or state.tour is None:
            return RedirectResponse("/tour", status_code=303)
        with state.tour.lock:
            state.tour.index = max(0, state.tour.index - 1)
            state.tour.just_done = ""
        return go(state.tour.index)

    @r.post("/tour/leave")
    async def tour_leave(request: Request):
        state.tour = None
        state.tour_finished = False
        return RedirectResponse("/", status_code=303)

    @r.get("/tour/now")
    async def tour_now():
        """Where the tour is, for tour.js to reload a panel left behind in another window."""
        n = state.tour.index + 1 if (state.mode == "fixtures" and state.tour is not None) else 0
        return JSONResponse({"step": n})

    @r.get("/static/tour.js")
    async def tour_js():
        return Response(SCRIPT_FILE.read_bytes(), media_type="text/javascript")

    return r
