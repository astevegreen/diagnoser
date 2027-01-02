"""The local page (PLAN §4.5). In M0 it holds the settings gate and this machine's status.

Protections, all checked on every request:
- `Host` must be `127.0.0.1:<port>`; writes must also carry `Origin: http://127.0.0.1:<port>`
  (only `POST /_reopen`, which a second launch calls from Python, may omit it);
- with real data, every request needs the session cookie. The browser gets it once, by
  trading a one-time token (60 s, single use, never printed or written to disk) at `/_auth`;
- strict headers: a CSP with no scripts at all, no framing, no caching, and a referrer
  policy that keeps the token out of any `Referer`.

The words typed in the search box stay out of addresses and logs (search.py).

A request that fails shows one fixed text, with the same headers; its traceback goes to `.local/logs/`
and nothing to the console, because it can hold a path or a file name.

Owner-only actions live on the pages (the files of `serve/`), never in the CLI:
- confirming the agent data settings (the settings gate), and revoking that confirmation;
- M1.0: assigning a profile to each document in a raw root that mixes people;
- M1: reviewing and verifying staged documents (review.py), one per screen;
- M1: the spot check of FHIR imports (spotcheck.py);
- M1: reading results out of a document kept as a local note (results.py);
- M1: dropping or restoring one row of a verified document (rowdrop.py);
- M1: the de-dup override, on the Duplicates page (dedup.py);
- M1: closing or dismissing a follow-up on the trends page (followups.py);
- marking a report the records mention but don't hold, and drafting a request for it (serve/missing.py);
- M1: confirming, changing, taking out or rejecting LOINC map entries, and saving the suggested codes together (mappings.py).
- M2a: the medication log: adding, starting, changing a dose, stopping, and confirming the current list (medications.py),
  and answering the reconciliation queue (reconcile.py), confirming an agent's proposal among them;
  mapping or dismissing the phone entries whose item name matched nothing, adding items for them, and saving,
  changing and removing aliases, and logging or dismissing quick notes (phone_queue.py).
- M2b: issues: reporting, editing, closing and reopening an issue, logging a check-in, and acknowledging a
  red-flag banner (issues.py, redflags.py); which labs an issue's differential sees (every test or the ones the
  owner ticks, and how many of each test's newest results).
- M3: possibilities: a hypothesis's status, ruling something out with a reason, and withdrawing that (possibilities.py).

The inventory screen shows file names, because this page is the one place
real names may appear (PLAN §4.2).
"""

from __future__ import annotations

import sqlite3
import threading

from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response

from diagnoser.errors import UserError
from diagnoser.serve import paper_meds
from diagnoser.serve import lab_marks as marks_page
from diagnoser.serve import paper_diagnoses as dx_page
from diagnoser.serve import tour as _tour
from diagnoser.serve import home_page, inventory_page, issues_phone, medicines_page, review_page, review_rows_page, settings_page, source_pages, trends_page, upkeep
from diagnoser.serve.home_page import page_model  # noqa: F401
from diagnoser.serve.inventory_page import inventory_model  # noqa: F401
from diagnoser.serve.medicines_page import _maybe_start_bg_med_lookup
from diagnoser.serve.messages import MESSAGES
from diagnoser.serve.nav import (  # noqa: F401
    DATA_PAGES, NAV_GROUPS, PROFILE_SCOPED_PATHS, SIDEBAR_GROUPS, _kept_view, _pages_without_data, _safe_switch_target, build_nav_context,
)
from diagnoser.serve.page_base import (  # noqa: F401
    _DOC_FIELD, _EVENT_ID_RE, _PICTURE_FIELD, _PROFILE_RE, _REVIEW_DOC, _SCRIPT_PAGE_PATH, COOKIE, CSP, HERE, IDLE_MINUTES, MAX_FIELDS,
    PROFILE_COOKIE, SCRIPT_CSP, TEXT_COOKIE, THEME_COOKIE, THEMES, TOKEN_TTL_SECONDS, ServeState, _auto_rebuild, _closed, _enhance_integrity, _env,
    _has_checkin, _load, _logs_hint, _profiles, _refilled, _refresh_form, _render, _resolve_profile, _set_profile_cookie, _text_size, _theme, _undo_doc,
)


def create_app(state: ServeState) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    async def checked(request: Request, call_next) -> Response:
        if request.headers.get("host") != state.host:
            return PlainTextResponse("Wrong host.", status_code=421)
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin")
            if not (origin == state.origin or (origin is None and request.url.path == "/_reopen")):
                return PlainTextResponse("Wrong origin.", status_code=403)
        open_path = request.url.path in ("/_auth", "/_reopen")
        if state.needs_auth and not open_path and not state.valid_session(request.cookies.get(COOKIE)):
            return _closed(request, 403, "Sign-in needed", (
                "Open Diagnoser from its desktop shortcut. This window has no valid session."
            ))
        # Only an accepted request keeps the server alive; the two open paths are accepted by their own handlers.
        if not open_path:
            state.touch()
        pending = await _tour.before(state, request)  # the demo's tour: a step this request ends
        response = await call_next(request)
        if request.method not in ("GET", "HEAD"):
            upkeep.forget(state)  # a form may have changed what waits
        _tour.after(state, pending, response)
        if open_path and response.status_code < 400:
            state.touch()
        return response

    @app.middleware("http")
    async def protect(request: Request, call_next):
        try:
            response = await checked(request, call_next)
        except Exception as exc:  # left alone, uvicorn would print the traceback and answer without the headers below
            state.log(exc)
            response = _closed(request, 500, "Something went wrong", (
                f"This page couldn't be shown. For the details, look for the newest error file in {_logs_hint(state)}."
            ))
        response.headers.setdefault("Referrer-Policy", "same-origin")
        # Only chart routes (by script hash) and progressive-enhancement form pages (SCRIPT_CSP) keep their own CSP; everything else gets strict CSP.
        keep_trends_csp = request.url.path.startswith("/trends/") and "content-security-policy" in response.headers
        keep_script_csp = (
            response.status_code in (200, 422)
            and _SCRIPT_PAGE_PATH.fullmatch(request.url.path) is not None
            and response.headers.get("content-security-policy") == SCRIPT_CSP
        )
        from diagnoser.serve import briefs as _briefs

        keep_brief_csp = (
            response.status_code == 200
            and _briefs.PREVIEW_PATH.fullmatch(request.url.path) is not None
            and response.headers.get("content-security-policy") == _briefs.PREVIEW_CSP
        )
        if not (keep_trends_csp or keep_script_csp or keep_brief_csp):
            response.headers["Content-Security-Policy"] = CSP
        if (
            state.mode == "fixtures"
            and state.tour is not None
            and response.headers.get("content-type", "").startswith("text/html")
            and response.headers.get("content-security-policy") in (CSP, SCRIPT_CSP)
        ):  # on the demo only, a page with the tour's panel runs tour.js; real pages never get this
            response.headers["Content-Security-Policy"] = _tour.TOUR_CSP
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        # The bundled chart library is named by its content hash, so the browser may keep it; nothing else is cached.
        immutable = request.url.path.startswith("/static/plotly-") and response.status_code == 200
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if immutable else "no-store"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        return response

    @app.exception_handler(UserError)
    async def owner_can_fix(request: Request, exc: UserError):
        """A file the owner keeps by hand is malformed, and the route had nothing to show without it. The text is safe to show."""
        return _closed(request, 422, "This page can't be shown", f"{exc}.")

    @app.exception_handler(sqlite3.DatabaseError)
    async def cache_unreadable(request: Request, exc: sqlite3.DatabaseError):
        state.log(exc)
        return _closed(request, 503, "The records database can't be read", (
            "Press Update database on Setup, then reload this page. It makes a new database from your files. "
            f"If this comes back after that, look for the newest error file in {_logs_hint(state)}."
        ))

    @app.get("/_auth")
    async def auth(request: Request, t: str = ""):
        if state.take_token(t):
            response = RedirectResponse("/", status_code=302)
            response.set_cookie(COOKIE, state.new_session(), httponly=True, samesite="strict", path="/")
        elif state.valid_session(request.cookies.get(COOKIE)):
            response = RedirectResponse("/", status_code=302)
        else:
            response = _closed(request, 403, "Link expired", (
                "This link works once, within a minute. Open Diagnoser from its desktop shortcut again."
            ))
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.post("/_reopen")
    async def reopen(to: str = ""):
        threading.Thread(target=state.reopen_window, args=(_tour.reopen_path(to),), daemon=True).start()
        return Response(status_code=204)

    @app.post("/_quit")
    async def quit_(request: Request):
        if state.shutdown is not None:
            threading.Timer(0.2, state.shutdown).start()
        return _closed(request, 200, "Stopped", "Diagnoser has stopped. You can close this window.")

    app.include_router(settings_page.router(state))
    app.include_router(home_page.router(state))
    app.include_router(settings_page.saves_router(state))
    app.include_router(inventory_page.router(state))
    app.include_router(review_page.router(state))
    app.include_router(review_rows_page.router(state))
    app.include_router(trends_page.router(state))
    app.include_router(source_pages.router(state))
    app.include_router(medicines_page.router(state))
    app.include_router(issues_phone.router(state))

    from diagnoser.serve.backup_page import backup_router
    from diagnoser.serve.setup import setup_router
    from diagnoser.serve.card import card_router
    from diagnoser.serve.share import share_router

    app.include_router(setup_router(state, _render, _load, MESSAGES))
    app.include_router(backup_router(state, _render, _load))
    app.include_router(share_router(state, _render, _load))
    app.include_router(card_router(state, _render, _load))

    from diagnoser.serve import briefs, diaries, genome, missing, panels, possibilities, ranges, results, safety, search, sent, spotcheck, timelines, whose

    app.include_router(briefs.router(state))
    app.include_router(possibilities.router(state))
    app.include_router(spotcheck.router(state))
    app.include_router(paper_meds.router(state, _maybe_start_bg_med_lookup))
    app.include_router(dx_page.router(state))
    app.include_router(marks_page.router(state))
    app.include_router(results.router(state))
    app.include_router(timelines.router(state))
    app.include_router(diaries.router(state))
    app.include_router(genome.router(state))
    app.include_router(_tour.router(state))
    app.include_router(ranges.router(state))
    app.include_router(panels.router(state))
    _trends_model, _ = trends_page.models(state)
    app.include_router(missing.router(state, _trends_model))
    app.include_router(upkeep.router(state))
    app.include_router(safety.router(state))
    app.include_router(search.router(state))
    app.include_router(whose.router(state))
    app.include_router(sent.router(state, _render, _load, build_nav_context))

    @app.get("/static/plotly-{digest}.min.js")
    async def plotly_js(digest: str):
        from diagnoser import trends

        body, path, _ = trends.plotly_js()
        if path != f"/static/plotly-{digest}.min.js":
            return PlainTextResponse("Not found.", status_code=404)
        return Response(body, media_type="text/javascript")

    @app.get("/static/app.css")
    async def css():
        return Response((HERE / "static" / "app.css").read_bytes(), media_type="text/css")

    @app.get("/static/enhance.js")
    async def enhance_js():
        return Response((HERE / "static" / "enhance.js").read_bytes(), media_type="text/javascript")

    return app
