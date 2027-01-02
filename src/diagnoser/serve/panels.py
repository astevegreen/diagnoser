"""The routes of the Panel names page (`/panels`): the owner accepts a drafted panel as written or with their own
ticks, declines it, or withdraws an accepted one.

These routes are the only callers of `panels`' writers: no CLI command writes a decision, and no agent does. A
decision counts for everyone in the house (`panels.py` says why). A form carries only a draft's id, its tests' keys
and its names, each checked against the draft, so nothing typed is stored. `create_app`'s middleware guards the
routes like every other (Host, Origin, session).
"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from diagnoser import address, panel_drafts, panels, trends
from diagnoser.dates import day_words, local_day
from diagnoser.errors import UserError
from diagnoser.serve.range_facts import _people
from diagnoser.serve.ranges import _WRITE_FAILED, _text

MESSAGES = {
    "panel_accepted": ("ok", "Accepted as written. Follow-ups that name this panel now look for its tests."),
    "panel_changed": ("ok", "Accepted with your ticks; it's marked as changed by you."),
    "panel_withdrawn": ("ok", "Withdrawn. Follow-ups that name this panel find nothing by it."),
    "panel_declined": ("ok", "Declined. The draft stays here if you change your mind."),
}


def _status(draft: panel_drafts.Draft, decided: panels.Decisions) -> tuple[str, str]:
    """(badge level, text) for the owner's answer to one draft."""
    digest = panel_drafts.draft_hash(draft)
    held, declined = decided.accepted.get(draft.panel_id), decided.declined.get(draft.panel_id)
    if held is not None:
        day = day_words(local_day(held["accepted_at"]))
        if held["draft_hash"] != digest:
            return "warn", f"accepted {day}; the draft has changed since"
        return "ok", f"changed by you {day}" if held["changed"] else f"accepted as written {day}"
    if declined is not None:
        day = day_words(local_day(declined["declined_at"]))
        return "calm", f"declined {day}" + ("" if declined["draft_hash"] == digest else "; the draft has changed since")
    return "calm", "not accepted"


def page_model(state, cfg) -> dict:
    root, tokens = cfg.data_root, [p["token"] for p in _people(cfg.data_root)]
    try:
        decided = panels.decisions_now(root, tokens)
    except (OSError, ValueError):  # its text can hold a path
        decided = panels.Decisions(skipped=1)
    conn = None
    try:
        conn = trends.open_cache(state.ctx.cache_db)
        cache = "none" if conn is None else "stale" if panels.stale(conn, root) else "current"
    except (sqlite3.Error, UserError):  # a cache of another layout
        cache = "stale"
    finally:
        if conn is not None:
            conn.close()

    drafts = []
    for d in panel_drafts.DRAFTS:
        held = decided.accepted.get(d.panel_id)
        ticked_tests = {t["key"] for t in held["tests"]} if held else {t.key for t in d.tests if t.on}
        ticked_names = set(held["names"]) if held else {n.text for n in d.names if n.on}
        drafts.append({
            "id": d.panel_id, "name": d.name, "note": d.note, "hash": panel_drafts.draft_hash(d), "sources": d.sources, "status": _status(d, decided),
            "accepted": held, "conditional_word": d.conditional_word,
            "size": sum(t.on and not t.conditional for t in d.tests),
            "tests": [{"key": t.key, "label": t.label, "codes": t.codes, "names": t.names, "conditional": t.conditional, "on": t.on,
                       "ticked": t.key in ticked_tests} for t in d.tests],
            "names": [{"text": n.text, "ambiguous": n.ambiguous, "sourced": n.sourced, "on": n.on, "ticked": n.text in ticked_names}
                      for n in d.names],
        })
    known = {d.panel_id for d in panel_drafts.DRAFTS}
    return {"has_people": bool(tokens), "drafts": drafts, "cache": cache, "skipped": decided.skipped,
            "orphans": [p for pid, p in sorted(decided.accepted.items()) if pid not in known]}


def _draft(form) -> panel_drafts.Draft:
    wanted = _text(form, "panel_id")
    for d in panel_drafts.DRAFTS:
        if d.panel_id == wanted:
            if _text(form, "draft_hash") != panel_drafts.draft_hash(d):
                raise UserError("that draft changed since the page was shown; read it again, then decide")
            return d
    raise UserError("that panel isn't in the table")


def router(state) -> APIRouter:
    from diagnoser.serve.nav import build_nav_context
    from diagnoser.serve.page_base import _auto_rebuild, _load, _render

    r = APIRouter()

    def page(request: Request, cfg, status: int = 200, message=None, error=None):
        return _render(
            "panels.html", status, mode=state.mode, message=message, error=error,
            rebuild_notice=state.pop_rebuild_notice() if status == 200 else None,
            nav=build_nav_context(state, request, cfg), **page_model(state, cfg),
        )

    @r.get("/panels")
    async def panels_page(request: Request, msg: str = ""):
        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/", status_code=303)
        return page(request, cfg, message=MESSAGES.get(msg))

    async def act(request: Request, action):
        """Run one owner decision; refuse it whole (422, nothing written) or refresh the cache and go back."""
        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/panels", status_code=303)
        form = await request.form()
        tokens = [p["token"] for p in _people(cfg.data_root)]
        try:
            msg, panel_id = action(cfg, form, tokens)
        except (UserError, OSError) as exc:
            return page(request, cfg, 422, error=str(exc) if isinstance(exc, UserError) else _WRITE_FAILED)
        _auto_rebuild(state, cfg)
        return RedirectResponse(f"/panels?msg={msg}#panel-{address.code('panel', panel_id)}", status_code=303)

    def accept(cfg, form, tokens):
        draft = _draft(form)
        panels.accept(cfg.data_root, tokens, cfg.machine_id, panel_drafts.accepted(draft))
        return "panel_accepted", draft.panel_id

    def change(cfg, form, tokens):
        draft = _draft(form)
        try:
            made = panel_drafts.accepted(draft, form.getlist("tests"), form.getlist("names"))
        except (ValueError, TypeError):
            raise UserError("that test or name isn't in the draft") from None
        panels.accept(cfg.data_root, tokens, cfg.machine_id, made)
        return ("panel_changed" if made["changed"] else "panel_accepted"), draft.panel_id

    def decline(cfg, form, tokens):
        draft = _draft(form)
        panels.decline(cfg.data_root, tokens, cfg.machine_id, draft)
        return "panel_declined", draft.panel_id

    def withdraw(cfg, form, tokens):
        panel_id = _text(form, "panel_id")
        panels.withdraw(cfg.data_root, tokens, cfg.machine_id, panel_id)
        return "panel_withdrawn", panel_id

    @r.post("/panels/accept")
    async def panels_accept(request: Request):
        return await act(request, accept)

    @r.post("/panels/change")
    async def panels_change(request: Request):
        return await act(request, change)

    @r.post("/panels/decline")
    async def panels_decline(request: Request):
        return await act(request, decline)

    @r.post("/panels/withdraw")
    async def panels_withdraw(request: Request):
        return await act(request, withdraw)

    return r
