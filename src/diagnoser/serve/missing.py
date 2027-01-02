"""Trends' "Mentioned, not found here" (missing_records.py): the list, the owner's marks and the drafted request.

The list says what it couldn't check: a database that is missing or behind, event files or lines that can't be read,
documents not read in yet. An empty list with any of those never reads as nothing missing.

A mark is written by `POST /trends/{profile}/missing` alone. The request is the answer to `POST /trends/{profile}/request`,
so nothing of it is in an address: the page is made from the profile's name and birth date and shown once. It is
never written, logged or sent, and its text boxes belong to no form, so the browser can't post them back.
"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from diagnoser import brief, docname, events, followups, missing_records, panels, trends
from diagnoser.errors import UserError
from diagnoser.serve import loose_ends
from diagnoser.serve.ranges import _WRITE_FAILED

_UNREADABLE = (UserError, OSError, ValueError, KeyError, AttributeError, sqlite3.Error)


def _problems(state, root, conn, profile: str) -> list[str]:
    """Why the list may lack something or show too much, in words; empty when every source was read."""
    out = []
    try:
        if why := events.problem(root):
            out.append(f"{why[:1].upper()}{why[1:]}, so a mark or a closed follow-up may be missing here.")
    except _UNREADABLE:
        out.append("The event files couldn't be checked, so a mark or a closed follow-up may be missing here.")
    try:
        why = loose_ends._database(state, root, profile) or ("the database lacks a panel name you decided on" if panels.stale(conn, root) else "")
    except _UNREADABLE:
        why = "the database couldn't be checked against your files"
    if why:
        out.append(f"{why[:1].upper()}{why[1:]}, so this list may be out of date.")
    return out


def section(state, cfg, conn: sqlite3.Connection, profile: str, follow_ups: list[dict]) -> dict:
    """What the page shows for one person. `error` says the list couldn't be made at all."""
    root = cfg.data_root if cfg is not None else None
    if root is None or not root.is_dir():
        return {"error": "the records folder isn't open"}
    try:
        gaps = missing_records.apply_marks(root, conn, profile, missing_records.find(conn, profile, follow_ups))
        seen = missing_records.coverage(conn, profile)
    except Exception as exc:  # it must show as not checked, and never take the charts down
        state.log(exc)
        return {"error": "the records couldn't be searched"}
    return {
        "error": "", "problems": _problems(state, root, conn, profile), **seen,
        "open": [g for g in gaps if g.mark == missing_records.OPEN],
        "asked": [g for g in gaps if g.mark == missing_records.ASKED],
        "settled": [g for g in gaps if g.mark in (missing_records.HAVE, missing_records.NOT_NEEDED)],
    }


def router(state, trends_model) -> APIRouter:
    from diagnoser.serve.nav import build_nav_context
    from diagnoser.serve.page_base import _load, _PROFILE_RE, _render

    r = APIRouter()

    async def act(profile: str, request: Request, action):
        """Find the gap the form names among those the page would list now, and run `action(cfg, gap, form)`."""
        cfg = _load(state)
        conn = trends.open_cache(state.ctx.cache_db)
        if cfg is None or not cfg.data_root or conn is None or not _PROFILE_RE.fullmatch(profile):
            if conn is not None:
                conn.close()
            return RedirectResponse("/trends", status_code=303)
        try:
            if profile not in trends.profiles(conn):
                return RedirectResponse("/trends", status_code=303)
            form = {k: v for k, v in (await request.form()).multi_items() if isinstance(v, str)}
            closed = followups.closed_in_files(cfg.data_root, profile, conn)
            gaps = missing_records.find(conn, profile, trends.open_follow_ups(conn, profile, closed))
            gap = missing_records.pick(missing_records.apply_marks(cfg.data_root, conn, profile, gaps), form.get("gap", ""))
            return action(cfg, gap, form)
        except (UserError, OSError) as exc:
            error = str(exc) if isinstance(exc, UserError) else _WRITE_FAILED  # an OSError's text can hold a path
        finally:
            conn.close()
        model = trends_model(request, profile)
        return _render("trends.html", 422, mode=state.mode, message=None, error=error,
                       nav=build_nav_context(state, request, cfg, model.get("profile", profile)), **model)

    @r.post("/trends/{profile}/missing")
    async def mark(profile: str, request: Request):
        def save(cfg, gap, form):
            ev = missing_records.mark(cfg.data_root, profile, cfg.machine_id, gap, form.get("status", ""))
            msg = "missing_open" if ev["status"] == missing_records.OPEN else "missing_marked"
            return RedirectResponse(f"/trends?profile={profile}&msg={msg}#not-found", status_code=303)

        return await act(profile, request, save)

    @r.post("/trends/{profile}/request")
    async def draft(profile: str, request: Request):
        def show(cfg, gap, form):
            who = brief.identity(cfg.data_root, profile)
            m = gap.mentions[0]
            return _render("request.html", mode=state.mode, profile=profile, gap=gap, known=who, blank=missing_records.BLANK,
                           text=missing_records.draft(gap, who, docname.label(m["doc_type"], m["doc_date"])),
                           nav=build_nav_context(state, request, cfg, profile))

        return await act(profile, request, show)

    return r
