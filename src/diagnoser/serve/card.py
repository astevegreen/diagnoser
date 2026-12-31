"""The large-print card (owner, 26 Dec 2026): the medicines taken now, the active issues and the allergies of one
person, to print and carry.

It takes its content from the brief (`brief.current`), so the two can't disagree: the same medicines and doses
(`regimen.standings`), issues and allergies, and the brief's own sentences where something is unconfirmed, waiting
or not on file, and its positive skin tests apart from the allergies (`skin_tests.py`). Unlike the brief it lists every open issue.

Of those three sections it leaves out what the brief prints: the stopped medicines, the test-confirmed negatives,
each medicine's kind, each issue's history and severities, and how many diagnoses from papers aren't answered yet (and
the cited page of an allergy, as the card has no pages after it). It writes nothing. Its Print button is the brief
preview's script (`brief-preview.js`), so the page asks for `SCRIPT_CSP`.
"""

from __future__ import annotations

from fastapi import APIRouter, Request

from diagnoser import brief, papers_left
from diagnoser.errors import UserError

# The brief's sections the card doesn't print.
LEFT_OUT = ("labs", "possibilities", "questions", "open_loops")


def card_router(state, render, load) -> APIRouter:
    from diagnoser.serve.app import SCRIPT_CSP, _profiles, _resolve_profile, _set_profile_cookie, build_nav_context
    from diagnoser.serve.briefs import preview_js

    router = APIRouter()

    @router.get("/card")
    def card_page(request: Request, profile: str = ""):
        cfg = load(state)
        root = cfg.data_root if cfg is not None and cfg.data_root else None
        tokens = [t for t, _ in _profiles(root)]
        active = _resolve_profile(request, tokens, profile)
        made, now, error = None, None, None
        if active:
            try:
                now, _papers = brief.allergies_now(root, state.ctx.cache_db, active)
                made = brief.current(root, state.ctx.cache_db, active, hidden=LEFT_OUT, stale_ok=True,
                                     limits={"issues": None}, said=now, papers=papers_left.waiting(cfg, active))
            except (UserError, OSError) as exc:  # never part of a card: it says why, and where to go
                error = str(exc) if isinstance(exc, UserError) else "a file couldn't be opened just now"
        resp = render(
            "card.html",
            422 if error else 200,
            headers={"Content-Security-Policy": SCRIPT_CSP},
            mode=state.mode,
            configured=root is not None,
            profile=active,
            brief=made,
            s=made["sections"] if made else None,
            identity=brief.identity(root, active) if made else {},
            allergy=now,
            may_be_one=brief.MAY_BE_ONE,
            papers_said=papers_left.lines(made.get("papers")) if made else [],
            script_sri=preview_js()[1],
            error=error,
            nav=build_nav_context(state, request, cfg, active),
        )
        if profile and profile in tokens:
            _set_profile_cookie(resp, profile)
        return resp

    return router
