"""Thin FastAPI router for the guided Setup page (`/setup`) and its pipeline actions."""

from __future__ import annotations

import re

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse
from markupsafe import Markup

from diagnoser import sent_papers, setup_actions, setup_fixes, setup_page, setup_people, setup_reading
from diagnoser.errors import GateRefused, UserError
from diagnoser.serve import banner_links, refill
from diagnoser.serve.setup_forms import forms_router
from diagnoser.serve.setup_parts import (
    _beside_the_form,
    _logs_hint,
)
from diagnoser.serve.setup_read import read_router
from diagnoser.serve.setup_runs import backup_runs_router, runs_router
from diagnoser.serve.setup_sending import sending_router
from diagnoser.serve.setup_tasks import tasks_router

_KEY_SAVED = ("gemini_key_saved", "gemini_key_demo")


def setup_router(state, render, load, messages: dict[str, tuple[str, str]]) -> APIRouter:
    from diagnoser.serve.nav import build_nav_context
    from diagnoser.serve.page_base import _enhance_integrity, _SCRIPT_PAGE_PATH, SCRIPT_CSP

    router = APIRouter()

    def _script_props(request: Request, status: int) -> tuple[dict[str, str] | None, str | None]:
        if status in (200, 422) and _SCRIPT_PAGE_PATH.fullmatch(request.url.path) is not None:
            return {"Content-Security-Policy": SCRIPT_CSP}, _enhance_integrity()
        return None, None

    def _page(
        request: Request,
        status: int = 200,
        msg: str = "",
        error: str | None = None,
        notice: tuple[str, str] | None = None,
        *,
        error_fixes: list[setup_fixes.FixAction] | None = None,
        notice_fixes: list[setup_fixes.FixAction] | None = None,
        active_section: str | None = None,
        typed: tuple[str, dict[str, str]] | None = None,
        emptying: tuple[str, dict[str, str], dict[str, int]] | None = None,
        sent: tuple[str, str, dict] | None = None,
    ):
        """`sent` is a refused form to show filled in again: its address, its section's anchor, and what it held."""
        if sent is not None:
            error_fixes = _beside_the_form(error_fixes or [], sent[1])
            # A link in the reason itself would open Setup afresh too: it goes to the section on this page.
            error = Markup(re.sub(rf'href="/setup(?:{sent[1]})?"', f'href="{sent[1]}"', banner_links.linked(error)))
        inferred_section = active_section or (setup_fixes.section_from_fixes(error_fixes) if error_fixes else None)
        model = setup_page.page_model(state, active_section=inferred_section)
        if typed is not None:
            setup_people.keep_typed(model["identities_forms"], *typed)
        if emptying is not None:
            setup_people.ask_to_empty(model["identities_forms"], *emptying)
        banner = notice if notice is not None else messages.get(msg)
        computed_notice_fixes = (
            notice_fixes
            if notice_fixes is not None
            else (setup_fixes.suggest_notice_fixes(notice[1]) if notice is not None else [])
        )
        headers, enhance_sri = _script_props(request, status)
        resp = render(
            "setup.html",
            status,
            headers=headers,
            enhance_sri=enhance_sri,
            message=banner,
            notice_fixes=computed_notice_fixes,
            error=error,
            error_fixes=error_fixes or [],
            papers_after_key=msg in _KEY_SAVED and model["has_gemini_key"] and bool(model["profiles"]),
            nav=build_nav_context(state, request, model.get("cfg")),
            **model,
        )
        return resp if sent is None else refill.answer(resp, sent[0], sent[2])

    def _run_action(
        request: Request,
        action_fn,
        *,
        action: str = "",
        extra_labels: dict[str, str] | None = None,
        active_section: str | None = None,
        sent: tuple[str, str, dict] | None = None,
    ):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        if not state.run_lock.acquire(blocking=False):
            return _page(
                request,
                409,
                error="Another setup task is already running. Wait a moment and try again.",
                error_fixes=setup_fixes.suggest_fixes("already running", action=action, status_code=409),
                active_section=active_section,
                sent=sent,
            )
        try:
            summary = action_fn(state, cfg)
        except GateRefused as exc:
            plain, fixes = setup_fixes.explain_error(
                state.ctx,
                cfg,
                str(exc),
                extra_labels=extra_labels,
                action=action,
                status_code=403,
                is_fixtures=(state.mode == "fixtures"),
            )
            return _page(request, 403, error=plain + sent_papers.after(exc), error_fixes=fixes, active_section=active_section, sent=sent)
        except setup_reading.NotAllRead as exc:
            return _page(request, 422, error=setup_fixes.redact_message(state.ctx, cfg, str(exc), extra_labels=extra_labels) + sent_papers.after(exc),
                         error_fixes=[exc.fix], active_section=active_section)
        except UserError as exc:
            plain, fixes = setup_fixes.explain_error(
                state.ctx,
                cfg,
                str(exc),
                extra_labels=extra_labels,
                action=action,
                status_code=422,
                is_fixtures=(state.mode == "fixtures"),
            )
            if isinstance(exc, setup_reading.PagesOverCeiling):
                fixes = [setup_fixes.FixAction("Check this batch's pages", exc.href), *fixes]
            return _page(request, 422, error=plain + sent_papers.after(exc), error_fixes=fixes, active_section=active_section, sent=sent)
        except Exception as exc:
            state.log(exc)
            return _page(
                request,
                500,
                error=f"That setup task couldn't finish. For details, look for the newest error file in {_logs_hint(state)}.{sent_papers.after(exc)}",
                error_fixes=[setup_fixes.FixAction("Back to Setup", "/setup")],
                active_section=active_section,
                sent=sent,
            )
        finally:
            state.run_lock.release()
        level = setup_actions.backup_level(state.ctx) if action == "backup" else "ok"
        state.set_setup_notice(level, setup_fixes.redact_message(state.ctx, cfg, summary, extra_labels=extra_labels))
        return RedirectResponse("/setup", status_code=303)

    @router.get("/setup")
    async def setup_get(request: Request, msg: str = ""):
        notice = state.pop_setup_notice()
        # After adding a person, open the privacy list so their names go in next.
        section = "identities" if msg == "profile_added" else None
        return _page(request, msg=msg, notice=notice, active_section=section)

    router.include_router(forms_router(state, load, _page))
    router.include_router(runs_router(_run_action))

    sending_routes, _authors, _to_review = sending_router(state, render, load, messages)

    router.include_router(read_router(state, render, load, messages, _script_props, _run_action, _authors))
    router.include_router(backup_runs_router(state, load, _page, _run_action))
    router.include_router(sending_routes)

    router.include_router(tasks_router(state, render, load, _page, _script_props, _to_review))

    return router
