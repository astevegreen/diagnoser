"""The Diaries page and its charts (diaries.py): one template for every kind of diary."""

from __future__ import annotations

import re
from datetime import datetime, timedelta

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, RedirectResponse

from diagnoser import address, dates, diaries, events, issues, medications
from diagnoser.errors import UserError
from diagnoser.layout import PROFILE

PERIODS = ((30, "30 days"), (90, "90 days"), (365, "1 year"))
NEWEST = 30  # entries listed before the rest is folded


def _period(value: str | None) -> int:
    return next((n for n, _ in PERIODS if str(n) == value), PERIODS[1][0])


def _summary(book: diaries.Book, diary: diaries.Diary, days: int) -> diaries.Summary:
    today = datetime.now(dates.LOCAL_ZONE).date()
    return diaries.summary(book, diary, (today - timedelta(days=days - 1)).isoformat(), today.isoformat())


def router(state) -> APIRouter:
    from diagnoser.serve.messages import MESSAGES
    from diagnoser.serve.nav import build_nav_context
    from diagnoser.serve.page_base import (
        _auto_rebuild, _EVENT_ID_RE, _load, _profiles, _render, _resolve_profile, _set_profile_cookie, _text_size,
        _theme,
    )
    from diagnoser.serve.timelines import _chart

    r = APIRouter()

    def _page(request: Request, cfg, profile: str, diary: diaries.Diary, status: int = 200, form: dict | None = None, correcting: str = "", settling: str = "", **more):
        root = cfg.data_root
        chosen = _resolve_profile(request, [t for t, _ in _profiles(root)], profile)
        now, days = datetime.now(dates.LOCAL_ZONE), _period(request.query_params.get("days"))
        model: dict = {}
        if chosen:
            book = diaries.load(root, chosen)
            entries = book.of(diary)
            if correcting not in book.entries or book.entries[correcting].none or book.entries[correcting].diary.key != diary.key:
                correcting = ""
            if settling not in book.held or book.held[settling].diary.key != diary.key or book.held[settling].none:
                settling = ""
            if settling:
                correcting = ""
            if form is None and settling:
                form = book.held[settling].form
            if form is None:
                form = diaries.as_form(book.entries[correcting]) if correcting else {
                    "at_date": [now.date().isoformat()], "at_time": [f"{now:%H:%M}" if diary.span == diaries.MOMENT else ""]}
            made = _summary(book, diary, days)
            mine = [i for i in issues.load(root, chosen).issues.values() if i["profile"] == chosen]
            linked = book.links.get(diary.key)
            model = {
                "summary": made, "said": diaries.said(made) if made.entries else [], "newest": entries[:NEWEST], "older": entries[NEWEST:], "removed": book.of(diary, removed=True),
                "held": [h for h in book.held.values() if h.diary.key == diary.key], "waiting": {d.key: sum(h.diary.key == d.key for h in book.held.values()) for d in diaries.DIARIES},
                "kept": {d.key: len(book.of(d)) for d in diaries.DIARIES}, "unread": book.unread, "problem": events.problem(root, chosen),
                "linked": next((i for i in mine if i["issue_id"] == linked), None),
                "issues": sorted((i for i in mine if i["status"] == "active" or i["issue_id"] == linked), key=lambda i: i["title"].casefold()),
            }
        resp = _render("diaries.html", status, mode=state.mode, profile=chosen, diaries=diaries.DIARIES, diary=diary, days=days, periods=PERIODS, form=form or {}, correcting=correcting, settling=settling,
                       today=now.date().isoformat(), text_max=diaries.TEXT_MAX, nav=build_nav_context(state, request, cfg, chosen),
                       **{"message": None, "error": None, "copies": 0, "asked": "", "undo": "", "undo_restores": False} | more, **model)
        if profile and profile == chosen:
            _set_profile_cookie(resp, profile)
        return resp

    @r.get("/diaries")
    def diaries_page(request: Request, profile: str = "", diary: str = "", msg: str = "", undo: str = "", correct: str = "", held: str = ""):
        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/", status_code=303)
        undoes = msg in ("diary_saved", "diary_removed") and _EVENT_ID_RE.fullmatch(undo or "")
        return _page(request, cfg, profile, address.find("diary", diary, diaries.DIARIES) or diaries.DIARIES[0], correcting=correct, settling=held, message=MESSAGES.get(msg) if msg.startswith("diary_") else None,
                     undo=undo if undoes else "", undo_restores=msg == "diary_removed")

    @r.post("/diaries/{profile}/{key}")
    async def diary_save(request: Request, profile: str, key: str):
        cfg, diary = _load(state), address.find("diary", key, diaries.DIARIES)
        if cfg is None or not cfg.data_root or diary is None or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/diaries", status_code=303)
        raw = await request.form()
        form = {k: [v for v in raw.getlist(k) if isinstance(v, str)] for k in raw}
        action = "".join(form.get("action", [])[:1])
        try:
            msg, entry_id = diaries.act(cfg.data_root, profile, diary, form, cfg.machine_id)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "the event file couldn't be written; try again"
            entry = action in ("save", "correct") and form.get("none") != ["1"]
            # What was typed comes back, unless some of it is an identifier: that is never shown again.
            flat = {f"{k}:{n}": v for k, vs in form.items() for n, v in enumerate(vs) if k.startswith("f:")}
            typed = form if entry and (not flat or medications.shown_again(cfg.data_root, flat)) else {k: v for k, v in form.items() if not k.startswith("f:")} if entry else None
            target = "".join(form.get("entry_id", [])[:1])
            return _page(request, cfg, profile, diary, 422, form=typed, correcting=target if action == "correct" else "", settling="".join(form.get("held", [])[:1]) if action == "save" else "", error=reason,
                         copies=getattr(exc, "copies", 0), asked=target if action == "restore" else "")
        _auto_rebuild(state, cfg)
        undo = f"&undo={entry_id}" if msg in ("diary_saved", "diary_removed") else ""
        return RedirectResponse(f"/diaries?profile={profile}&diary={address.code('diary', diary.key)}&msg={msg}{undo}", status_code=303)

    # Under /trends/, the one path whose responses may carry a chart's own policy (app.py's `protect`).
    @r.get("/trends/{profile}/diary/{key}.html")
    def diary_chart_page(request: Request, profile: str, key: str, days: str = ""):
        from diagnoser import diary_chart

        cfg, diary = _load(state), address.find("diary", key, diaries.DIARIES)
        if cfg is None or not cfg.data_root or diary is None or not re.fullmatch(PROFILE, profile) or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return PlainTextResponse("Not found.", status_code=404)
        made = _summary(diaries.load(cfg.data_root, profile), diary, _period(days))
        if not made.entries:
            return PlainTextResponse("Nothing was recorded in this period.", status_code=404)
        return _chart(lambda: diary_chart.chart_html(made, theme=_theme(request), text=_text_size(request)))

    return r
