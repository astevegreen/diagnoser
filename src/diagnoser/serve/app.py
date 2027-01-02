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

Owner-only actions live here, never in the CLI:
- confirming the agent data settings (the settings gate), and revoking that confirmation;
- M1.0: assigning a profile to each document in a raw root that mixes people;
- M1: reviewing and verifying staged documents (review.py), one per screen;
- M1: the spot check of FHIR imports (spotcheck.py);
- M1: reading results out of a document kept as a local note (results.py);
- M1: dropping or restoring one row of a verified document (rowdrop.py);
- M1: the de-dup override, on the Duplicates page (dedup.py);
- M1: closing or dismissing a follow-up on the trends page (followups.py);
- marking a report the records mention but don't hold, and drafting a request for it (missing_records.py);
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

import re
import secrets
import sqlite3
import threading
import tomllib
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI, Form, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response

from diagnoser import gates, skipped, verifylock
from diagnoser.config import ConfigError
from diagnoser.errors import GateRefused, UserError
from diagnoser.layout import check_layout
from diagnoser.serve import paper_meds
from diagnoser.serve import chart_offer
from diagnoser.serve import lab_marks as marks_page
from diagnoser.serve import paper_diagnoses as dx_page
from diagnoser.serve import tour as _tour
from diagnoser.serve import inventory_page, issues_phone, medicines_page, source_pages, trends_page, upkeep
from diagnoser.serve.inventory_page import inventory_model
from diagnoser.serve.medicines_page import _maybe_start_bg_med_lookup
from diagnoser.serve.messages import _UNDOABLE, MESSAGES
from diagnoser.serve.nav import (  # noqa: F401
    DATA_PAGES, NAV_GROUPS, PROFILE_SCOPED_PATHS, SIDEBAR_GROUPS, _kept_view, _pages_without_data, _safe_switch_target, build_nav_context,
)
from diagnoser.serve.page_base import (  # noqa: F401
    _DOC_FIELD, _EVENT_ID_RE, _PICTURE_FIELD, _PROFILE_RE, _REVIEW_DOC, _SCRIPT_PAGE_PATH, COOKIE, CSP, HERE, IDLE_MINUTES, MAX_FIELDS,
    PROFILE_COOKIE, SCRIPT_CSP, TEXT_COOKIE, THEME_COOKIE, THEMES, TOKEN_TTL_SECONDS, ServeState, _auto_rebuild, _closed, _enhance_integrity, _env,
    _has_checkin, _load, _logs_hint, _profiles, _refilled, _refresh_form, _render, _resolve_profile, _set_profile_cookie, _text_size, _theme, _undo_doc,
)


def page_model(state: ServeState) -> dict:
    ctx = state.ctx
    try:
        cfg, cfg_error = ctx.load(), None
    except ConfigError as exc:
        cfg, cfg_error = None, str(exc)
    model: dict = {
        "mode": state.mode, "cfg": cfg, "cfg_error": cfg_error, "enc": None, "layout": None, "profiles": [], "inv": None,
        "review_waiting": 0, "setup": None,
    }
    if cfg is not None:
        model["enc"] = gates.encryption_status(ctx, cfg)
        if cfg.data_root:
            model["layout"] = check_layout(cfg.data_root)
            model["profiles"] = _profiles(cfg.data_root)
            model["inv"] = inventory_model(cfg, listings=False)
            from diagnoser import review, setup_page

            try:
                model["review_waiting"] = len(review.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs)))
                model["setup"] = setup_page.build_checklist(state, cfg)
            except (UserError, OSError):
                pass  # Home's first block (loose_ends.py) names what couldn't be checked
    return model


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

    @app.post("/profile/switch")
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

    @app.post("/settings/theme")
    async def set_theme(request: Request):
        """Appearance only: a cookie the page reads for its colour scheme. No data, config or profile changes."""
        return await keep_look(request, THEME_COOKIE, "theme", THEMES)

    @app.post("/settings/text-size")
    async def set_text_size(request: Request):
        """Text size only: a cookie the page reads. No data, config or profile changes."""
        from diagnoser import trends

        return await keep_look(request, TEXT_COOKIE, "size", trends.TEXT_SCALES)

    def _render_home(
        request: Request,
        msg: str = "",
        profile: str = "",
        *,
        status: int = 200,
        home_note: dict | None = None,
        home_note_error: str | None = None,
        home_note_typed: dict | None = None,
        undo: str = "",
    ):
        from diagnoser import genome
        from diagnoser.serve import dashboard, loose_ends

        model = page_model(state)
        cfg = model.get("cfg")
        tokens = [t for t, _ in model["profiles"]]
        active = _resolve_profile(request, tokens, profile)
        try:
            samples = genome.samples(cfg.data_root) if cfg is not None and cfg.data_root else {}
        except (OSError, ValueError, AttributeError):
            samples = {}
        dash = dashboard.build_model(state, cfg, active, inv=model.get("inv"))
        loose = None
        if cfg is not None and not model.get("cfg_error"):
            enc = model.get("enc")
            blocked = not cfg.agent_settings.settled or bool(enc and cfg.portable and not enc.ok)
            loose = loose_ends.build(state, cfg, active, upkeep.reading(state, cfg, fresh=True), blocked)
        of_a_note = msg in ("checkin_logged", "note_issue_started")
        saved_here = of_a_note and cfg is not None and bool(cfg.data_root) and _has_checkin(cfg.data_root, active, undo)
        resp = _render(
            "index.html",
            status,
            message=MESSAGES.get(msg) if saved_here or not of_a_note else None,
            home_notice=state.pop_home_notice(),
            rebuild_notice=state.pop_rebuild_notice(),
            msg_key=msg,
            genome_samples=samples,
            dash=dash,
            loose=loose,
            marks=marks_page.home(state, cfg, active, undo if msg == "marks_seen" else "") if not model.get("cfg_error") else None,
            home_note=home_note,
            home_note_error=home_note_error,
            home_note_typed=home_note_typed,
            undo_checkin=undo if msg == "checkin_logged" and saved_here else "",
            tour_offer=_tour.offer(state, request, active),
            active_profile=active,
            nav=build_nav_context(state, request, cfg, active),
            **model,
        )
        if profile and profile in tokens:
            _set_profile_cookie(resp, profile)
        return resp

    @app.get("/")
    async def index(request: Request, msg: str = "", profile: str = "", undo: str = ""):
        return _render_home(request, msg=msg, profile=profile, undo=undo)

    @app.post("/home/scan-papers")
    def home_scan_papers(back: str = Form("")):
        """Add new papers, on Home and Review: look in the papers folders, then on to the page that shows what was found."""
        from diagnoser import inventory, setup_page

        here = "/review" if back == "review" else "/"

        cfg = _load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/?msg=noconfig", status_code=303)
        if not state.run_lock.acquire(blocking=False):
            state.set_home_notice("warn", "Another setup task is already running. Wait a moment and try again.")
            return RedirectResponse(here, status_code=303)
        try:
            setup_page.run_inventory_action(state, cfg)
            preview = setup_page.preview_extract(cfg)
            inv = inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json")
            owners = inventory.root_owners(cfg.data_root)
            waiting_author = setup_page.waiting_for_owner(cfg.data_root, inv)
            if preview.total_ready > 0 or preview.unmapped_csv > 0 or waiting_author > 0 or preview.refused:
                return RedirectResponse("/setup/run/extract", status_code=303)
            if inventory.unowned_folders(inv, owners):
                return RedirectResponse("/inventory#whose-folder", status_code=303)
            if inventory.needs_profile(inv, owners):
                return RedirectResponse("/inventory#assign", status_code=303)
            if inventory.undecided_pictures(inv):  # a photo of a paper is read only once the owner says it is one
                return RedirectResponse("/inventory#pictures", status_code=303)
            state.set_home_notice(*setup_page.nothing_new(state.ctx, cfg, preview))
            return RedirectResponse(here, status_code=303)
        except GateRefused as exc:
            plain, _ = setup_page.explain_error(
                state.ctx, cfg, str(exc), action="inventory", status_code=403, is_fixtures=(state.mode == "fixtures"),
            )
            state.set_home_notice("fail", plain)
            return RedirectResponse(here, status_code=303)
        except UserError as exc:
            plain, _ = setup_page.explain_error(
                state.ctx, cfg, str(exc), action="inventory", status_code=422, is_fixtures=(state.mode == "fixtures"),
            )
            state.set_home_notice("warn", plain)
            return RedirectResponse(here, status_code=303)
        except Exception as exc:
            state.log(exc)
            state.set_home_notice("fail", "Couldn't check your folders for new papers. Try again from Setup.")
            return RedirectResponse(here, status_code=303)
        finally:
            state.run_lock.release()

    @app.post("/home/quick-note/{profile}")
    async def home_quick_note(profile: str, request: Request):
        from diagnoser import issues, phone_queue, safety_rules

        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/", status_code=303)
        form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
        action = form.get("action")

        def draft(text: str, form_id: str) -> dict | None:
            """The note read into a check-in's fields; None when the files it is read against can't be read."""
            try:
                return phone_queue.draft_quick_note(cfg.data_root, profile, text) | {"form_id": form_id}
            except (UserError, OSError):
                return None

        if action == "draft":
            text = " ".join((form.get("note") or "").split())
            if not text:
                return _render_home(request, profile=profile, status=422, home_note_error="Type a quick note first")
            draft_model = draft(text, secrets.token_hex(8))
            if draft_model is None:
                return _render_home(
                    request,
                    profile=profile,
                    status=422,
                    home_note_error="your files couldn't be read; your note is still below, so try again",
                    home_note_typed={"notes": text},
                )
            return _render_home(request, profile=profile, status=200, home_note=draft_model)
        if action == "confirm":
            form_id = form.get("form_id") or ""
            try:
                book = issues.load(cfg.data_root, profile)
                issue_id = str(form.get("issue_id") or "")
                if issue_id == "new":
                    saved = issues.note_on_a_new_issue(cfg.data_root, profile, form, cfg.machine_id,
                                                       form_id if re.fullmatch(r"[0-9a-f]{16}", form_id) else secrets.token_hex(8))
                    _auto_rebuild(state, cfg)
                    return RedirectResponse(f"/?profile={profile}&msg=note_issue_started&undo={saved}#home-quick-note", status_code=303)
                if (profile, issue_id) not in book.issues:
                    raise UserError("pick the issue this note is about")
                sent = {"form_id": form_id} if re.fullmatch(r"[0-9a-f]{16}", form_id) else {}
                checkin = issues.checkin_event(cfg.data_root, issue_id, form, None, **sent)
                checkin_id = issues.already_logged(cfg.data_root, profile, book, checkin)
                if checkin_id is None:
                    issues._write(cfg.data_root, book, profile, cfg.machine_id, [], checkin)
                    checkin_id = checkin["id"]
            except (UserError, OSError) as exc:
                reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be read or written; try again"
                return _render_home(
                    request,
                    profile=profile,
                    status=422,
                    home_note=draft(form.get("notes") or "", form_id),
                    home_note_error=reason,
                    # `ticked`: the warning-sign boxes' own words, for when there is no draft to show them ticked in
                    home_note_typed=form | {"ticked": safety_rules.labels(k for k in safety_rules.SIGNS if form.get(safety_rules.SIGN_FIELD + k))},
                )
            _auto_rebuild(state, cfg)
            return RedirectResponse(f"/?profile={profile}&msg=checkin_logged&undo={checkin_id}#home-quick-note", status_code=303)
        return RedirectResponse(f"/?profile={profile}#home-quick-note", status_code=303)

    @app.post("/settings/profile")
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

    @app.post("/settings/agent-data")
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

    @app.post("/settings/agent-data/not-used")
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

    @app.post("/settings/agent-data/revoke")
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

    app.include_router(inventory_page.router(state))

    @app.get("/review")
    async def review_queue_page(request: Request, msg: str = "", undo: str = "", ruled: str = "", marks: str = "", charts: str = ""):
        from diagnoser import note_reading, review

        cfg = _load(state)
        auto_read = bool(cfg.auto_read_digital_labs) if cfg is not None else False
        items = review.queue_items(cfg.data_root, auto_read=auto_read) if cfg is not None and cfg.data_root else []
        dismissed = review.dismissed_items(cfg.data_root) if cfg is not None and cfg.data_root else []
        local_notes = note_reading.verified_notes(cfg.data_root) if cfg is not None and cfg.data_root else []
        sample_rows = review.sample_items(cfg.data_root, auto_read=auto_read, cfg=cfg) if cfg is not None and cfg.data_root else []
        progress = (
            review.progress_counts(cfg.data_root, auto_read=auto_read)
            if cfg is not None and cfg.data_root
            else {"verified": 0, "waiting": 0, "total": 0, "skipped": 0}
        )
        notice = state.pop_rebuild_notice()
        scan_notice = state.pop_home_notice()  # Add new papers, pressed here, found nothing or couldn't look
        nav = build_nav_context(state, request, cfg)
        people = bool(cfg is not None and cfg.data_root and _profiles(cfg.data_root))
        if cfg is not None and cfg.data_root:
            nav["skipped"] = skipped.with_review_files(nav["skipped"], cfg.data_root)
        if items:
            return _render(
                "review_queue.html",
                mode=state.mode,
                cfg=cfg,
                items=items,
                sample_rows=sample_rows,
                progress=progress,
                message=MESSAGES.get(msg),
                rebuild_notice=notice,
                scan_notice=scan_notice,
                people=people,
                error=None,
                nav=nav,
                dismissed=dismissed,
                local_notes=local_notes,
                undo=_undo_doc(undo) if msg in _UNDOABLE else "",
                ruled=_undo_doc(ruled),
                marked=marks_page.after_verify(state, cfg, marks),
                chart_offer=chart_offer.after_verify(state, cfg, charts),
            )
        return _render(
            "review_done.html",
            mode=state.mode,
            cfg=cfg,
            sample_rows=sample_rows,
            progress=progress,
            message=MESSAGES.get(msg),
            rebuild_notice=notice,
            scan_notice=scan_notice,
            people=people,
            error=None,
            nav=nav,
            dismissed=dismissed,
            local_notes=local_notes,
            undo=_undo_doc(undo) if msg in _UNDOABLE else "",
            ruled=_undo_doc(ruled),
            marked=marks_page.after_verify(state, cfg, marks),
            chart_offer=chart_offer.after_verify(state, cfg, charts),
        )

    @app.get("/review/next")
    async def review_next(msg: str = "", undo: str = "", ruled: str = "", marks: str = "", charts: str = ""):
        from diagnoser import review

        cfg = _load(state)
        q = review.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs)) if cfg is not None and cfg.data_root else []
        suffix = f"?msg={msg}" if msg in MESSAGES else ""
        if suffix and msg in _UNDOABLE and _undo_doc(undo):
            suffix += f"&undo={undo}"
        if suffix and _undo_doc(ruled):
            suffix += f"&ruled={ruled}"
        if suffix and _undo_doc(marks):
            suffix += f"&marks={marks}"
        if suffix and _undo_doc(charts):
            suffix += f"&charts={charts}"
        if q:
            return RedirectResponse(f"/review/{q[0][0]}/{q[0][1]}{suffix}", status_code=303)
        return RedirectResponse(f"/review{suffix}", status_code=303)

    @app.get("/review/{profile}/{doc_id}")
    async def review_doc(request: Request, profile: str, doc_id: str, msg: str = "", undo: str = "", ruled: str = "", marks: str = "", charts: str = "", view: str = ""):
        from diagnoser import review, setup_page

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        try:
            model = review.screen(cfg.data_root, profile, doc_id, cfg=cfg)
        except UserError:
            return RedirectResponse("/review", status_code=303)
        lock = verifylock.other(cfg.data_root, cfg.machine_id)  # only read: a GET writes nothing, a save or verify takes it
        return _render(
            "review.html",
            mode=state.mode,
            message=MESSAGES.get(msg),
            rebuild_notice=state.pop_rebuild_notice(),
            error=None,
            lock=lock,
            reextract=setup_page.reextract_state(cfg.data_root, profile, doc_id),
            nav=build_nav_context(state, request, cfg, profile),
            undo=_undo_doc(undo) if msg in _UNDOABLE else "",
            ruled=_undo_doc(ruled),
            marked=marks_page.after_verify(state, cfg, marks),
            chart_offer=chart_offer.after_verify(state, cfg, charts, f"/review/{profile}/{doc_id}"),
            show_all=view == "all",
            **model,
        )

    @app.post("/review/{profile}/{doc_id}")
    async def review_save(profile: str, doc_id: str, request: Request):
        from diagnoser import date_settle, review, sending

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        form = {k: v for k, v in (await request.form(max_fields=MAX_FIELDS)).multi_items() if isinstance(v, str)}
        form.setdefault("drawn_from", "")  # a form that doesn't say which record it was drawn from is refused too

        def refused(exc: review.RecordChanged):
            return _render(
                "review.html", 409, mode=state.mode, message=None, error=str(exc), error_prefix="Not saved: ", lock=None,
                nav=build_nav_context(state, request, cfg, profile), **review.refused_screen(cfg.data_root, profile, doc_id, form),
            )

        action = form.get("action")
        # "Open them all" and "Show doubtful rows only": the draft is saved, and the page comes back with those rows open or folded.
        show_all = action == "draft_all"
        if action != "dismiss":  # that names no row and saves nothing typed
            try:
                review.check_page(cfg.data_root, profile, doc_id, form)
            except review.RecordChanged as exc:
                return refused(exc)
        verifylock.hold(cfg.data_root, cfg.machine_id)
        try:
            if action == "verify" and form.get("whose") == "other":
                review.save_draft(cfg.data_root, profile, doc_id, form)
                return RedirectResponse(f"/review/{profile}/{doc_id}/not-mine", status_code=303)
            if action == "verify":
                ev = review.verify(cfg.data_root, profile, doc_id, form, cfg.machine_id, cfg=cfg)
                try:  # the author the owner just confirmed is the one a later send goes by
                    sending.keep_author(cfg.data_root, doc_id, form.get("authored_by"))
                except (UserError, OSError) as exc:
                    state.log(exc)
                _auto_rebuild(state, cfg)
                msg_key = "revised" if ev["revision"] > 1 else "verified"
                if paper_meds.waits(state, cfg, profile, doc_id):  # its medicines beside the list, then the next paper
                    target = f"{paper_meds.path(profile, doc_id)}?msg={'paper_verified' if msg_key == 'verified' else msg_key}"
                elif dx_page.waits(state, cfg, profile, doc_id):  # then the diagnoses it names, beside the person's issues
                    target = f"{dx_page.path(profile, doc_id)}?msg={'dx_verified' if msg_key == 'verified' else msg_key}"
                elif review.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs)):
                    target = f"/review/next?msg={msg_key}"
                else:
                    target = f"/review?msg={msg_key}"
                if review.ruled_out(cfg.data_root, profile, doc_id):
                    target += f"&ruled={profile}/{doc_id}"
                if marks_page.after_verify(state, cfg, f"{profile}/{doc_id}"):
                    target += f"&marks={profile}/{doc_id}"
                if chart_offer.after_verify(state, cfg, f"{profile}/{doc_id}"):
                    target += f"&charts={profile}/{doc_id}"
                return RedirectResponse(target, status_code=303)
            if action == "dismiss":
                review.dismiss(cfg.data_root, profile, doc_id, cfg.machine_id, reason=form.get("reason", ""))
                _auto_rebuild(state, cfg)
                target = "/review/next" if review.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs)) else "/review"
                return RedirectResponse(f"{target}?msg=dismissed&undo={profile}/{doc_id}", status_code=303)
            if action == "apply_date":
                review.apply_candidate_date(cfg.data_root, profile, doc_id, form, form.get("picked_doc_date", ""))
                return RedirectResponse(f"/review/{profile}/{doc_id}?msg=date_applied", status_code=303)
            if action and action.startswith("add_line-"):
                table = review.add_line(cfg.data_root, profile, doc_id, form, action.removeprefix("add_line-"))
                return RedirectResponse(f"/review/{profile}/{doc_id}?msg=line_added#add-{table}", status_code=303)
            if action in ("read_month_first", "read_day_first"):
                order = action.removeprefix("read_")
                if review.said_only_the_order(cfg.data_root, profile, doc_id, form) and date_settle.switch(cfg.data_root, profile, doc_id, order, cfg):
                    _auto_rebuild(state, cfg)
                    waiting = review.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs))
                    if (profile, doc_id) in waiting:  # some of its rows still need a person
                        return RedirectResponse(f"/review/{profile}/{doc_id}?msg=order_auto_read_part", status_code=303)
                    return RedirectResponse(f"/review{'/next' if waiting else ''}?msg=order_auto_read", status_code=303)
                review.apply_date_order(cfg.data_root, profile, doc_id, form, order)
                return RedirectResponse(f"/review/{profile}/{doc_id}?msg=order_applied", status_code=303)
            review.save_draft(cfg.data_root, profile, doc_id, form)
            if (term := form.get("term", "").strip()) and action in ("draft", "draft_all", "draft_doubtful"):
                # Enter in "Text to mask" presses the review form's Save draft: keep the text there, and mask nothing yet.
                return _render(
                    "review.html", 200, mode=state.mode, lock=None, mask_term=term, mask_field=form.get("field", ""), show_all=show_all,
                    message=("ok", "Draft saved. Nothing is masked yet: press Mask this everywhere to add the text in its box to the privacy list."),
                    nav=build_nav_context(state, request, cfg, profile), **review.screen(cfg.data_root, profile, doc_id, cfg=cfg),
                )
        except review.RecordChanged as exc:
            return refused(exc)
        except (UserError, OSError) as exc:
            # Keep what was typed, and show the screen again with the reason (rendered here, never put in a URL).
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be written; try again"
            try:
                try:
                    review.save_draft(cfg.data_root, profile, doc_id, form)
                    model = review.screen(cfg.data_root, profile, doc_id, cfg=cfg)
                except OSError:
                    reason += ". The draft couldn't be saved: what you typed is only in the fields below, so keep this page open until a save works"
                    model = review.screen(cfg.data_root, profile, doc_id, typed=form, cfg=cfg)
            except review.RecordChanged as exc2:
                return refused(exc2)
            except UserError:
                reason += ". The staging file couldn't be read: what you typed is only in the fields below, so keep this page open until a save works"
                model = review.fallback_screen(profile, doc_id, form)
            return _render(
                "review.html",
                422,
                mode=state.mode,
                message=None,
                error=reason,
                lock=None,
                show_all=show_all,
                nav=build_nav_context(state, request, cfg, profile),
                **model,
            )
        if action in ("draft_all", "draft_doubtful"):
            return RedirectResponse(f"/review/{profile}/{doc_id}?msg=draft{'&view=all' if show_all else ''}#rows-shown", status_code=303)
        return RedirectResponse(f"/review/{profile}/{doc_id}?msg=draft", status_code=303)

    @app.post("/review/{profile}/{doc_id}/reextract")
    async def review_reextract(profile: str, doc_id: str, request: Request):
        from diagnoser import review, setup_page

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        error, status = None, 422
        if not state.run_lock.acquire(blocking=False):
            error, status = "Another task is already running. Wait a moment and try again.", 409
        else:
            try:
                setup_page.run_reextract_action(state, cfg, profile, doc_id)
            except GateRefused as exc:
                error, status = str(exc), 403
            except UserError as exc:
                error = str(exc)
            except Exception as exc:
                state.log(exc)
                error, status = "The re-extract couldn't finish; look for the newest error file in the logs folder.", 500
            finally:
                state.run_lock.release()
        if error is None:
            return RedirectResponse(f"/review/{profile}/{doc_id}?msg=reextracted", status_code=303)
        try:
            model = review.screen(cfg.data_root, profile, doc_id, cfg=cfg)
        except UserError:
            return RedirectResponse("/review", status_code=303)
        return _render(
            "review.html", status, mode=state.mode, message=None, error=error, error_prefix="Not re-extracted: ", lock=None,
            nav=build_nav_context(state, request, cfg, profile), **model,
        )

    @app.post("/review/{profile}/{doc_id}/mask")
    async def review_mask(profile: str, doc_id: str, request: Request):
        from diagnoser import review

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        form = {k: v for k, v in (await request.form(max_fields=MAX_FIELDS)).multi_items() if isinstance(v, str)}
        form.setdefault("drawn_from", "")
        term = form.get("term", "")
        field = form.get("field", "")
        rows_sent = form.get("action") == "mask"  # the review form's button: what was typed in the rows comes with it
        try:
            review.check_page(cfg.data_root, profile, doc_id, form)
        except review.RecordChanged as exc:
            return _render(
                "review.html", 409, mode=state.mode, message=None, error_prefix="Not masked: ", lock=None, mask_term=term, mask_field=field,
                error=f"{exc}. Nothing was masked either: open the document as it is now, then type the text to mask again"
                if rows_sent else
                "This document changed since you opened this page, so nothing was written. It is shown below as it is now, "
                "with your text still in the box: press Mask this everywhere again. Fields you had changed and not saved aren't "
                "shown; your browser's Back button may still have them",
                nav=build_nav_context(state, request, cfg, profile),
                **(review.refused_screen(cfg.data_root, profile, doc_id, form) if rows_sent else review.screen(cfg.data_root, profile, doc_id, cfg=cfg)),
            )
        verifylock.hold(cfg.data_root, cfg.machine_id)
        try:
            if rows_sent:  # kept as a draft first, so the masking below reaches what was typed by the same rules as the rest
                try:
                    review.save_draft(cfg.data_root, profile, doc_id, form)
                except OSError as exc:  # nothing is masked yet, so what was typed can be shown again as it was
                    state.log(exc)
                    return _render(
                        "review.html", 422, mode=state.mode, message=None, lock=None, error_prefix="Not masked: ",
                        error="a file couldn't be written; what you typed is only in the fields below, so keep this page open and try again",
                        nav=build_nav_context(state, request, cfg, profile), **review.screen(cfg.data_root, profile, doc_id, typed=form, cfg=cfg),
                    )
            res = review.mask_and_rescrub(cfg.data_root, profile, term, field, cfg.machine_id)
        except (UserError, OSError) as exc:
            if isinstance(exc, OSError):
                state.log(exc)
            verified_updated = getattr(exc, "verified_updated", 0)
            if verified_updated > 0:
                _auto_rebuild(state, cfg)
                rebuild_notice = state.pop_rebuild_notice()
            else:
                rebuild_notice = None
            reason = str(exc) if isinstance(exc, UserError) else "the privacy list or a record couldn't be updated; try again"
            try:
                model = review.screen(cfg.data_root, profile, doc_id, cfg=cfg)
            except UserError:
                return _closed(request, 422, "Not updated", reason)
            return _render(
                "review.html",
                422,
                mode=state.mode,
                message=None,
                rebuild_notice=rebuild_notice,
                error=reason,
                lock=None,
                nav=build_nav_context(state, request, cfg, profile),
                **model,
            )
        n = res["staged_updated"] + res["verified_updated"]
        counts_msg = f"Now hidden in {n} paper{'' if n == 1 else 's'} Diagnoser had already read." if n else "No paper that Diagnoser had already read needed a change."
        if res["verified_updated"] > 0:
            _auto_rebuild(state, cfg)
            rb = state.pop_rebuild_notice()
            if rb and rb[0] == "warn":
                state.set_rebuild_notice("warn", f"{counts_msg} {rb[1]}")
            else:
                state.set_rebuild_notice("ok", counts_msg)
        else:
            state.set_rebuild_notice("ok", counts_msg)
        if note := review.emptied_note(res["emptied"]):
            state.add_rebuild_notice("warn", note)
        return RedirectResponse(f"/review/{profile}/{doc_id}?msg=masked_saved", status_code=303)

    @app.get("/review/{profile}/{doc_id}/ai-view")
    async def review_ai_view(request: Request, profile: str, doc_id: str):
        from diagnoser import review

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return PlainTextResponse("Not found.", status_code=404)
        try:
            model = review.ai_preview(cfg.data_root, state.ctx.cache_db, profile, doc_id)
        except FileNotFoundError:
            return PlainTextResponse("Not found.", status_code=404)
        return _render(
            "review_ai.html",
            mode=state.mode,
            nav=build_nav_context(state, request, cfg, profile),
            **model,
        )

    @app.post("/review/{profile}/{doc_id}/dismiss")
    async def review_dismiss(profile: str, doc_id: str, request: Request):
        from diagnoser import review

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        form = {k: v for k, v in (await request.form()).multi_items() if isinstance(v, str)}
        verifylock.hold(cfg.data_root, cfg.machine_id)
        try:
            review.dismiss(cfg.data_root, profile, doc_id, cfg.machine_id, reason=form.get("reason", ""))
        except (UserError, OSError) as exc:
            if isinstance(exc, OSError):
                state.log(exc)
            reason = str(exc) if isinstance(exc, UserError) else "the staging file couldn't be updated; try again"
            items = review.queue_items(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs))
            progress = review.progress_counts(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs))
            tpl = "review_queue.html" if items else "review_done.html"
            return _render(
                tpl,
                422,
                mode=state.mode,
                cfg=cfg,
                items=items,
                progress=progress,
                message=None,
                rebuild_notice=None,
                error=reason,
                nav=build_nav_context(state, request, cfg, profile),
            )
        _auto_rebuild(state, cfg)
        return RedirectResponse(f"/review?msg=dismissed&undo={profile}/{doc_id}", status_code=303)

    @app.post("/trust/{profile}/confirm-row")
    async def trust_confirm_row(profile: str, request: Request):
        import re as _re
        from diagnoser import review

        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/review", status_code=303)
        form = await request.form()
        doc_id = str(form.get("doc_id") or "")
        if not _re.fullmatch(review.DOC_ID, doc_id):
            return _closed(request, 422, "Not confirmed", "Invalid document id.")
        table = str(form.get("table") or "")
        rk = str(form.get("row_key") or "")
        source = str(form.get("source") or "sample")
        return_to = str(form.get("return_to") or "review")
        try:
            review.confirm_row(cfg.data_root, profile, doc_id, table, rk, cfg.machine_id, source=source)
        except (UserError, OSError) as exc:
            if isinstance(exc, OSError):
                state.log(exc)
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be written; try again"
            return _closed(request, 422, "Not confirmed", f"{reason}.")
        _auto_rebuild(state, cfg)
        if return_to == "briefs":
            return RedirectResponse(f"/briefs?profile={profile}&msg=row_confirmed#confirm-brief-rows", status_code=303)
        return RedirectResponse("/review?msg=row_confirmed", status_code=303)

    @app.post("/trust/{profile}/reject-row")
    async def trust_reject_row(profile: str, request: Request):
        import re as _re
        from diagnoser import review, verifylock

        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/review", status_code=303)
        form = await request.form()
        doc_id = str(form.get("doc_id") or "")
        if not _re.fullmatch(review.DOC_ID, doc_id):
            return _closed(request, 422, "Not saved", "Invalid document id.")
        table = str(form.get("table") or "")
        rk = str(form.get("row_key") or "")
        reason_in = str(form.get("reason") or "")
        return_to = str(form.get("return_to") or "review")
        try:
            event = review.reject_row(cfg.data_root, profile, doc_id, table, rk, cfg.machine_id, reason=reason_in)
        except (UserError, OSError) as exc:
            if "already open" in str(exc):
                return RedirectResponse(f"/review/{profile}/{doc_id}", status_code=303)
            if isinstance(exc, OSError):
                state.log(exc)
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be written; try again"
            return _closed(request, 422, "Not saved", f"{reason}.")
        if event["kind"] == "document_reopened":  # a document a person verified: the value is put right there
            verifylock.hold(cfg.data_root, cfg.machine_id)
            return RedirectResponse(f"/review/{profile}/{doc_id}?msg=reopened", status_code=303)
        _auto_rebuild(state, cfg)
        if return_to == "briefs":
            return RedirectResponse(f"/briefs?profile={profile}&msg=row_rejected#confirm-brief-rows", status_code=303)
        return RedirectResponse("/review?msg=row_rejected", status_code=303)

    @app.post("/review/{profile}/{doc_id}/restore")
    async def review_restore(profile: str, doc_id: str, request: Request):
        from diagnoser import not_mine, review

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        counts = False
        try:
            if not_mine.is_away(cfg.data_root, profile, doc_id):
                counts = not_mine.put_back(cfg.data_root, profile, doc_id, cfg.machine_id)
            else:
                review.restore(cfg.data_root, profile, doc_id, cfg.machine_id)
        except (UserError, OSError) as exc:
            if isinstance(exc, OSError):
                state.log(exc)
            reason = str(exc) if isinstance(exc, UserError) else "the staging file couldn't be updated; try again"
            items = review.queue_items(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs))
            return _render(
                "review_queue.html" if items else "review_done.html",
                422,
                mode=state.mode,
                cfg=cfg,
                items=items,
                progress=review.progress_counts(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs)),
                message=None,
                rebuild_notice=None,
                error=reason,
                nav=build_nav_context(state, request, cfg, profile),
                dismissed=review.dismissed_items(cfg.data_root),
                undo="",
            )
        _auto_rebuild(state, cfg)
        return RedirectResponse(f"/review/{profile}/{doc_id}{'/rows?msg=put_back' if counts else '?msg=restored'}", status_code=303)

    @app.post("/review/{profile}/{doc_id}/reopen")
    async def review_reopen(profile: str, doc_id: str):
        from diagnoser import review

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        try:
            review.reopen(cfg.data_root, profile, doc_id, cfg.machine_id)
        except UserError as exc:
            if "already open" in str(exc):
                return RedirectResponse(f"/review/{profile}/{doc_id}", status_code=303)
            return RedirectResponse(f"/trends?profile={profile}&msg=noreopen", status_code=303)
        except OSError:
            return RedirectResponse(f"/trends?profile={profile}&msg=noreopen", status_code=303)
        verifylock.hold(cfg.data_root, cfg.machine_id)  # only once the reopen succeeded: a failed one leaves no lock
        return RedirectResponse(f"/review/{profile}/{doc_id}?msg=reopened", status_code=303)

    @app.get("/review/{profile}/{doc_id}/rows")
    async def review_rows(request: Request, profile: str, doc_id: str, msg: str = ""):
        from diagnoser import rowdrop

        cfg = _load(state)
        try:
            model = rowdrop.page_model(cfg.data_root, profile, doc_id, auto_read=bool(cfg.auto_read_digital_labs)) if cfg is not None and cfg.data_root else None
        except UserError:
            model = None
        if model is None:
            return RedirectResponse("/trends", status_code=303)
        return _render(
            "review_rows.html",
            mode=state.mode,
            message=MESSAGES.get(msg),
            error=None,
            nav=build_nav_context(state, request, cfg, profile),
            **model,
        )

    @app.post("/review/{profile}/{doc_id}/rows")
    async def review_rows_save(profile: str, doc_id: str, request: Request):
        from diagnoser import rowdrop

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/trends", status_code=303)
        form = {k: v for k, v in (await request.form()).multi_items() if isinstance(v, str)}
        try:
            if not form.get("row_key"):  # a position alone may be another row by now; `act` compares the name
                raise UserError(rowdrop.CHANGED)
            msg = rowdrop.act(cfg.data_root, profile, doc_id, form, cfg.machine_id)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "the event file couldn't be written; try again"
            try:
                model = rowdrop.page_model(cfg.data_root, profile, doc_id, auto_read=bool(cfg.auto_read_digital_labs))
            except UserError:
                return RedirectResponse("/trends", status_code=303)
            return _render(
                "review_rows.html",
                422,
                mode=state.mode,
                message=None,
                error=reason,
                nav=build_nav_context(state, request, cfg, profile),
                **model,
            )
        # As every other write to a verified document, and only once the drop succeeded: a failed one leaves no lock.
        verifylock.hold(cfg.data_root, cfg.machine_id)
        return RedirectResponse(f"/review/{profile}/{doc_id}/rows?msg={msg}", status_code=303)

    @app.get("/review/{profile}/{doc_id}/crop/{table}/{index}.png")
    async def review_row_crop(profile: str, doc_id: str, table: str, index: int):
        from diagnoser import review

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}") or not (review.is_staged(cfg.data_root, profile, doc_id) or review.verified_path(cfg.data_root, profile, doc_id).is_file()):
            return PlainTextResponse("Not found.", status_code=404)
        try:
            png = review.row_crop_png(cfg, cfg.data_root, profile, doc_id, table, index)
        except UserError as exc:
            return PlainTextResponse(str(exc), status_code=404)
        except Exception as exc:
            state.log(exc)
            return PlainTextResponse("This crop can't be shown: its file couldn't be read.", status_code=404)
        return Response(png, media_type="image/png")

    @app.get("/review/{profile}/{doc_id}/page/{n}.png")
    async def review_page_image(profile: str, doc_id: str, n: int):
        from diagnoser import review

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}") or not (
            review.is_staged(cfg.data_root, profile, doc_id) or review.verified_path(cfg.data_root, profile, doc_id).is_file()
        ):
            return PlainTextResponse("Not found.", status_code=404)
        try:
            png = review.page_png(cfg, doc_id, n)
        except UserError as exc:
            return PlainTextResponse(str(exc), status_code=404)
        except Exception as exc:  # a locked file, or a damaged one: MuPDF's errors derive straight from Exception
            state.log(exc)
            return PlainTextResponse("This page can't be shown: its file couldn't be read.", status_code=404)
        return Response(png, media_type="image/png")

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
